"""Confirm package bytes and LSPosed state independently of a business probe."""
from pathlib import Path
import re
import sqlite3
import tempfile
import time

from .apk_inputs import verify_installed_apk_hashes


def module_state(path, module):
    with sqlite3.connect(Path(path).resolve().as_uri() + '?mode=ro', uri=True) as db:
        rows = db.execute('SELECT enabled FROM modules_state WHERE module_pkg_name=? AND user_id=0',
                          (module,)).fetchall()
        scopes = db.execute('SELECT app_pkg_name FROM scope WHERE module_pkg_name=? AND user_id=0',
                            (module,)).fetchall()
    if len(rows) > 1 or (rows and rows[0][0] not in (0, 1)):
        raise ValueError('Ambiguous module state')
    return bool(rows and rows[0][0]), sorted(row[0] for row in scopes)


def installed_hashes(shell, package, files):
    paths = shell('pm', 'path', package).splitlines()
    if not paths or any(not re.fullmatch('package:/[a-zA-Z0-9_/+=.~-]+[.]apk', p) for p in paths):
        raise ValueError('Invalid installed package paths')
    digests = []
    for line in paths:
        path = line.removeprefix('package:')
        digest = shell('sha256sum', path).split()[0]
        digests.append(dict(sha256=digest, path=path))
    observed = dict(baseApkSha256=digests[0]['sha256'], splitApks=digests[1:])
    verify_installed_apk_hashes(observed, files)
    return observed


class Device:
    def __init__(self, probe, ctx, state, control):
        self.probe, self.ctx, self.state, self.control = probe, ctx, state, control

    def shell(self, *args):
        result = self.probe.adb(['shell', *args], 'verify-' + args[0])
        return result.stdout.decode().strip()

    def snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / 'modules_config.db'
            for suffix in ('', '-wal'):
                result = self.probe.adb(['exec-out', 'cat', '/data/adb/lspd/config/modules_config.db' + suffix],
                                        'read-state' + suffix, check=not suffix)
                if result.returncode == 0:
                    Path(str(db) + suffix).write_bytes(result.stdout)
            return module_state(db, self.ctx.profile['module']['packageName'])

    def ensure(self, phase):
        enabled = phase == 'on'
        self.control(enabled)
        host = self.ctx.profile['packageName']
        module = self.ctx.profile['module']['packageName']
        for _ in range(15):
            actual, scope = self.snapshot()
            if actual is enabled and (not enabled or host in scope):
                break
            time.sleep(1)
        else:
            raise ValueError('Module state or scope not confirmed')
        module_files = [dict(role='base', sha256=self.state['build']['module']['sha256'])]
        return dict(enabled=enabled, scope=scope,
                    module=installed_hashes(self.shell, module, module_files),
                    host=installed_hashes(self.shell, host, self.state['candidate']['identity']['apkFiles']))


def install(ctx, probe, state):
    """Install only the prepared module and ordered signed APK inputs."""
    import subprocess
    module = ctx.verify(state['build']['module'])
    apks = [str(ctx.verify(ref)) for ref in ctx.read(state['candidate']['bundle'])['apks']]
    manager = probe.output / 'manager.apk'
    with manager.open('wb') as dest:
        subprocess.run(['7z', 'e', '-so', probe.output / 'assets/lsposed.zip', 'manager.apk'],
                       stdout=dest, check=True, timeout=60)
    for label, path in [('manager', manager), ('module', module)]:
        probe.adb(['install', '--no-incremental', '-r', str(path)], 'install-' + label, timeout=120)
    command = 'install-multiple' if len(apks) > 1 else 'install'
    probe.adb([command, '--no-incremental', '-r', *apks], 'install-host', timeout=180)


def compile_probe(source, output, sdk):
    """Build device helpers in the x86 build job, not on the native device runner."""
    import subprocess
    android = sdk / 'platforms/android-37.2/android.jar'
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as classes:
        subprocess.run(['javac', '--release', '17', '-cp', android, '-d', classes, source],
                       check=True, timeout=90)
        subprocess.run([sdk / 'build-tools/37.0.0/d8', '--min-api', '28', '--lib', android,
                        '--output', output, *sorted(Path(classes).glob('*.class'))], check=True, timeout=90)
