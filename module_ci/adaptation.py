"""Stable checkpoint identity and common automated adaptation policy."""
import hashlib
from pathlib import PurePosixPath
import re


CLI_VERSION = '0.180.0-alpha.5.1'
MODEL = "gpt-6.3-astra"
REASONING = "xhigh"


def model_settings(model="", effort=""):
    model = model.strip() or MODEL
    effort = effort.strip() or REASONING
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._:/-]*", model):
        raise ValueError("Invalid Codex model ID")
    if effort not in {"none", "minimal", "low", "medium", "high", "xhigh"}:
        raise ValueError("Invalid Codex reasoning effort")
    return model, effort


def candidate_input_digest(report):
    base = report['identity']['apkSha256'].lower()
    if 'apkFiles' not in report:
        return base
    files = report['apkFiles']
    if not isinstance(files, list) or not files:
        raise ValueError('Candidate APK input list is empty')
    hashes = []
    for index, row in enumerate(files):
        if (not isinstance(row, dict) or row.get('role') != ('base' if index == 0 else 'split')
                or not isinstance(row.get('sha256'), str)
                or not re.fullmatch('[a-fA-F0-9]{64}', row['sha256'])):
            raise ValueError('Invalid candidate APK input')
        hashes.append(row['sha256'].lower())
    if hashes[0] != base:
        raise ValueError('Candidate base APK differs from its identity')
    # Keep existing single-APK issue markers and branch names stable.
    if len(hashes) == 1:
        return base
    return hashlib.sha256(b'impad-apk-set-v1\0' + b''.join(map(bytes.fromhex, hashes))).hexdigest()


def review_paths(policy, paths):
    if not policy or not paths:
        raise ValueError('No patch or adaptation disabled')
    for name in paths:
        path = PurePosixPath(name)
        if (path.is_absolute() or path.as_posix() != name or '..' in path.parts
                or any(part.startswith('.') for part in path.parts)
                or path.parts[0] in ('ci', 'scripts', 'compatibility', 'gradle', 'work')
                or name not in policy['files'] and not any(
                    name.startswith(directory + '/') for directory in policy['directories'])):
            raise ValueError('Patch outside the registered source and test scope')
