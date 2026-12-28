"""Measure the package sent to the JVM checker; never fill observed values from policy."""
import os
from pathlib import Path
import re
import subprocess
import zipfile

from .contract import validate


def signer(output, profile):
    digests = re.findall(r'^(?:Signer #\d+|V[1234](?:\.\d+)? Signer:) certificate SHA-256 digest: ([a-fA-F0-9]{64})$',
                         output, re.M)
    if len(digests) != 1 or digests[0].lower() not in profile['signers']:
        raise ValueError('Unexpected or multiple signing certificates')
    return digests[0].lower()


def inspect(ctx, bundle):
    inputs = ctx.read(bundle)['apks']
    tools = Path(os.environ['ANDROID_HOME']) / 'build-tools/37.0.0'
    files, abis = [], set()
    base = None
    for i, ref in enumerate(inputs):
        apk = ctx.verify(ref)
        cert = signer(subprocess.check_output([tools / 'apksigner', 'verify', '--print-certs', apk],
                                              timeout=180, text=True), ctx.profile)
        manifest = subprocess.check_output([tools / 'aapt2', 'dump', 'badging', apk], timeout=120, text=True)
        match = re.search(r"^package: name='([^']+)' versionCode='([0-9]+)' versionName='([^']*)'(.*)$",
                          manifest, re.M)
        if not match or match[1] != ctx.profile['packageName'] or bool(i) != ("split='" in match[4]):
            raise ValueError('APK package name or base/split role mismatch')
        current = (match[1], int(match[2]), cert)
        if i == 0:
            base = current
            version_name = match[3]
        elif current != base:
            raise ValueError('Inconsistent split APK identity')
        with zipfile.ZipFile(apk) as archive:
            abis.update(name.split('/')[1] for name in archive.namelist()
                        if re.fullmatch(r'lib/[^/]+/[^/]+[.]so', name))
        files.append(dict(role='split' if i else 'base', sha256=ref['sha256']))
    if not base or 'arm64-v8a' not in abis:
        raise ValueError('Host has no native ARM64 payload')
    identity = dict(packageName=base[0], versionCode=base[1], apkFiles=files)
    return validate('candidate', dict(identity=identity, signerSha256=base[2], versionName=version_name,
                                      abi='arm64-v8a', bundle=bundle))
