"""Bounded HTTPS transport and strong cache checks. Channel selection belongs to the caller."""
from http.client import HTTPException
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time
from urllib.parse import urlsplit
from typing import Optional
from urllib.request import build_opener, urlopen

from module_ci.contract import digest as file_sha256
from module_ci.download_url import SafeRedirectHandler, validate_download_target


MAX_APK_BYTES = 1_500_000_000
CHUNK_SIZE = 1024 * 1024
PROGRESS_INTERVAL_SECONDS = 10
PROGRESS_BAR_WIDTH = 30
MIB = 1024 * 1024


class ApkDigestMismatch(ValueError):
    """The downloaded bytes do not match the expected APK digest."""


class TruncatedDownload(HTTPException, ValueError):
    """The response ended before its advertised APK bytes arrived."""


class DownloadProgress:
    """Print timestamp-friendly progress lines so stalled downloads are visible in CI logs."""

    def __init__(self, name, total, stream=None, clock=time.monotonic, interval=PROGRESS_INTERVAL_SECONDS):
        self.name = name
        self.total = total if isinstance(total, int) and total > 0 else None
        self.stream = stream
        self.clock = clock
        self.interval = interval
        self.started = clock()
        self.last_report = self.started

    def update(self, received):
        now = self.clock()
        if now - self.last_report >= self.interval:
            self.report(received, now)

    def finish(self, received, status="done"):
        self.report(received, self.clock(), status)

    def report(self, received, now, status=""):
        elapsed = max(now - self.started, 0.0)
        speed = received / elapsed if elapsed > 0 else 0.0
        parts = [f"Downloading {self.name}:"]
        if self.total is not None:
            fraction = min(received / self.total, 1.0)
            filled = int(PROGRESS_BAR_WIDTH * fraction)
            parts += [
                "[" + "#" * filled + "-" * (PROGRESS_BAR_WIDTH - filled) + "]",
                f"{fraction * 100:5.1f}%",
                f"{received / MIB:.1f}/{self.total / MIB:.1f} MiB",
            ]
        else:
            parts.append(f"{received / MIB:.1f} MiB")
        parts += [f"{speed / MIB:.1f} MiB/s", f"elapsed {elapsed:.0f}s"]
        if self.total is not None and speed > 0 and received < self.total and not status:
            parts.append(f"ETA {(self.total - received) / speed:.0f}s")
        if status:
            parts.append(status)
        print(" ".join(parts), file=self.stream or sys.stderr, flush=True)
        self.last_report = now


def cache_matches(
    cache_dir: Path,
    url: str,
    content_length: Optional[int],
    last_modified: str,
    etag: str,
    expected_sha256: str,
) -> bool:
    if content_length is None or content_length <= 0 or not (last_modified or etag):
        return False

    metadata_path = cache_dir / "candidate.json"
    if not metadata_path.is_file():
        return False

    try:
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        if not isinstance(metadata, dict):
            return False
        cached_sha256 = metadata["sha256"]
        if not re.fullmatch(r"[a-f0-9]{64}", cached_sha256):
            return False
        apk_path = cache_dir / f"{cached_sha256}.apk"
        if metadata.get("url") != url:
            return False
        if metadata.get("content_length") != content_length:
            return False
        if metadata.get("last_modified", "") != last_modified:
            return False
        if metadata.get("etag", "") != etag:
            return False
        if apk_path.stat().st_size != content_length:
            return False
        if expected_sha256 and cached_sha256 != expected_sha256:
            return False
        return file_sha256(apk_path) == cached_sha256
    except (OSError, ValueError, KeyError, TypeError, UnicodeError, json.JSONDecodeError):
        return False


def header_metadata(headers) -> dict[str, object]:
    raw_length = headers.get("Content-Length")
    if raw_length is None:
        content_length = None
    else:
        try:
            content_length = int(raw_length)
        except ValueError as error:
            raise ValueError("Server returned an invalid Content-Length") from error
    return {
        "content_length": content_length,
        "last_modified": headers.get("Last-Modified", ""),
        "etag": headers.get("ETag", ""),
    }


def request_urlopen(request, timeout, allow_external=True):
    if os.environ.get('APK_DOWNLOAD_DIAGNOSTICS'):
        from module_ci.download_diagnostics import (
            DownloadTrace, TracedHTTPHandler, TracedHTTPSHandler, TracedResponse, error_fields,
        )
        trace = DownloadTrace(request)
        try:
            if allow_external:
                validate_download_target(request.full_url, resolver=trace.resolve)
            handlers = [TracedHTTPHandler(trace), TracedHTTPSHandler(trace)]
            if allow_external:
                handlers.append(SafeRedirectHandler(diagnostics=trace))
            response = build_opener(*handlers).open(request, timeout=timeout)
            return TracedResponse(response, trace)
        except Exception as error:
            trace.emit('request_error', **error_fields(error))
            raise
    if allow_external:
        validate_download_target(request.full_url)
        return build_opener(SafeRedirectHandler).open(request, timeout=timeout)
    return urlopen(request, timeout=timeout)


def write_metadata(path: Path, metadata: dict[str, object]) -> None:
    temporary_path: Optional[Path] = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=".candidate-metadata-",
            delete=False,
        ) as temporary:
            temporary_path = Path(temporary.name)
            json.dump(metadata, temporary, sort_keys=True)
            temporary.write("\n")
        os.replace(temporary_path, path)
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)


def fetch(url: str, cache_dir: Path, expected_sha256: str, remote: dict, open_response, *, deadline=None):
    """Stream a channel-validated GET into a content-addressed cache and publish it atomically."""
    if expected_sha256 and not re.fullmatch(r"[a-f0-9]{64}", expected_sha256):
        raise ValueError("Registered APK SHA-256 must contain 64 lowercase hexadecimal characters")

    cache_dir.mkdir(parents=True, exist_ok=True)
    metadata_path = cache_dir / "candidate.json"
    if cache_matches(
        cache_dir,
        url,
        remote.get("content_length"),
        str(remote.get("last_modified", "")),
        str(remote.get("etag", "")),
        expected_sha256,
    ):
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        apk_path = cache_dir / f"{metadata['sha256']}.apk"
        return apk_path, metadata["sha256"], True, remote

    temporary_path: Optional[Path] = None
    digest = hashlib.sha256()
    byte_count = 0
    try:
        with tempfile.NamedTemporaryFile(dir=cache_dir, prefix=".candidate-download-", delete=False) as temporary:
            temporary_path = Path(temporary.name)
            with open_response() as response:
                downloaded_headers = header_metadata(response.headers)
                remote_length = remote.get("content_length")
                downloaded_length = downloaded_headers.get("content_length")
                if remote_length is not None and downloaded_length is not None and remote_length != downloaded_length:
                    raise ValueError("APK Content-Length changed between HEAD and download")
                for header in ("last_modified", "etag"):
                    remote_value = remote.get(header)
                    downloaded_value = downloaded_headers.get(header)
                    if remote_value and downloaded_value and remote_value != downloaded_value:
                        raise ValueError(f"APK {header.replace('_', '-')} changed between HEAD and download")
                progress = DownloadProgress(
                    urlsplit(url).path.rsplit("/", 1)[-1],
                    remote_length if remote_length is not None else downloaded_length,
                )
                progress.report(0, progress.started)
                try:
                    # read1 returns whatever has arrived, so a slow transfer still reports progress.
                    for block in iter(lambda: response.read1(CHUNK_SIZE), b""):
                        if deadline is not None and time.monotonic() >= deadline:
                            raise TimeoutError('APK download exceeded the time budget')
                        byte_count += len(block)
                        if byte_count > MAX_APK_BYTES:
                            raise ValueError("APK exceeded the 1.5 GB safety limit")
                        digest.update(block)
                        temporary.write(block)
                        progress.update(byte_count)
                except BaseException as error:
                    progress.finish(byte_count, f"stopped: {type(error).__name__}")
                    raise
                progress.finish(byte_count)

        advertised_length = remote.get("content_length")
        if advertised_length is None:
            advertised_length = downloaded_headers.get("content_length")
        if advertised_length is not None and byte_count != advertised_length:
            raise TruncatedDownload(f"Downloaded byte count {byte_count} does not match Content-Length {advertised_length}")

        actual_sha256 = digest.hexdigest()
        if expected_sha256 and actual_sha256 != expected_sha256:
            raise ApkDigestMismatch(f"APK SHA-256 mismatch: expected {expected_sha256}, received {actual_sha256}")

        apk_path = cache_dir / f"{actual_sha256}.apk"
        os.replace(temporary_path, apk_path)
        temporary_path = None
        metadata = {
            "url": url,
            "sha256": actual_sha256,
            "content_length": byte_count,
            "last_modified": downloaded_headers.get("last_modified") or remote.get("last_modified", ""),
            "etag": downloaded_headers.get("etag") or remote.get("etag", ""),
        }
        write_metadata(cache_dir / "candidate.json", metadata)
        return apk_path, actual_sha256, False, metadata
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)
