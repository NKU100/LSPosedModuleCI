import hashlib
from pathlib import Path
import tempfile
import unittest
from module_ci.redroid import checked_digest


class ReDroidEnvironmentProbeTest(unittest.TestCase):
    def test_rejects_modified_framework_asset(self):
        with tempfile.TemporaryDirectory() as directory:
            asset = Path(directory) / 'framework.zip'
            asset.write_bytes(b'pinned framework')
            digest = hashlib.sha256(asset.read_bytes()).hexdigest()
            self.assertEqual(digest, checked_digest(asset, digest))
            asset.write_bytes(b'replaced framework')
            with self.assertRaisesRegex(ValueError, 'Asset hash mismatch'):
                checked_digest(asset, digest)

    def test_copied_init_rc_has_android_init_mode_independent_of_umask(self):
        from module_ci.redroid import Probe

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            template = root / 'template.rc'
            copied = root / 'context/system/etc/init/impad-magisk.rc'
            copied.parent.mkdir(parents=True)
            template.write_text('service test /system/bin/test\n')
            template.chmod(0o640)
            template_mode = template.stat().st_mode & 0o777
            sibling = copied.parent / 'existing.conf'
            sibling.write_text('preserve')
            sibling.chmod(0o600)

            old_umask = __import__('os').umask(0o002)
            try:
                Probe.copy_init_rc(template, copied)
            finally:
                __import__('os').umask(old_umask)

            self.assertEqual(copied.stat().st_mode & 0o777, 0o644)
            self.assertEqual(template.stat().st_mode & 0o777, template_mode)
            self.assertEqual(sibling.stat().st_mode & 0o777, 0o600)
            self.assertEqual(copied.read_bytes(), template.read_bytes())


if __name__ == '__main__':
    unittest.main()

class BootReconnectTest(unittest.TestCase):
    def test_retries_when_root_restart_temporarily_offlines_transport(self):
        from unittest.mock import patch
        import subprocess
        from module_ci.redroid import Probe
        with tempfile.TemporaryDirectory() as directory:
            probe = Probe(Path(directory))
            properties = iter([
                subprocess.CompletedProcess([], 1, b'', b'adb: device offline'),
                subprocess.CompletedProcess([], 0, b'properties', b'')])
            seen = []
            def shell(command, name, **kwargs):
                seen.append(name)
                if command == 'getprop sys.boot_completed':
                    return subprocess.CompletedProcess([], 0, b'1', b'')
                if command == 'getprop; ps -A':
                    return next(properties)
                raise AssertionError(command)
            with patch.object(probe, 'run'), patch.object(probe, 'adb', return_value=subprocess.CompletedProcess([], 0, b'', b'')), patch.object(probe, 'shell', side_effect=shell), patch('module_ci.redroid.time.sleep'):
                probe.boot('framework')
            self.assertEqual(seen.count('framework-properties'), 2)

    def test_reconnects_after_root_command_closes_the_transport(self):
        from unittest.mock import patch
        import subprocess
        from module_ci.redroid import Probe
        with tempfile.TemporaryDirectory() as directory:
            probe = Probe(Path(directory))
            roots = iter([subprocess.CompletedProcess([], 1, b'', b'closed'), subprocess.CompletedProcess([], 0, b'already root', b'')])
            def adb(args, name, **kwargs):
                if args == ['root']:
                    result = next(roots)
                    if kwargs.get('check', True) and result.returncode:
                        raise RuntimeError('root connection closed')
                    return result
                return subprocess.CompletedProcess([], 0, b'', b'')
            def shell(command, name, **kwargs):
                return subprocess.CompletedProcess([], 0, b'1' if command == 'getprop sys.boot_completed' else b'properties', b'')
            with patch.object(probe, 'run') as run, patch.object(probe, 'adb', side_effect=adb), patch.object(probe, 'shell', side_effect=shell), patch('module_ci.redroid.time.sleep'):
                probe.boot('magisk')
            self.assertGreaterEqual(run.call_count, 2)

class LifecycleTest(unittest.TestCase):
    def test_failed_framework_setup_always_cleans_up_and_saves_failure(self):
        from unittest.mock import patch
        import json
        from module_ci.redroid import Probe
        with tempfile.TemporaryDirectory() as directory:
            probe = Probe(Path(directory))
            with patch.object(probe, 'setup', side_effect=RuntimeError('Binder unavailable')), patch.object(probe, 'cleanup') as cleanup:
                self.assertFalse(probe.execute())
            cleanup.assert_called_once()
            report = json.loads((probe.output / 'report.json').read_text())
            self.assertEqual(report['status'], 'FAILED')
            self.assertIn('Binder unavailable', report['reason'])

    def test_diagnostic_timeout_does_not_skip_container_removal(self):
        from unittest.mock import patch
        import subprocess
        from module_ci.redroid import Probe
        with tempfile.TemporaryDirectory() as directory:
            probe = Probe(Path(directory))
            probe.container_id = 'owned'
            commands = []
            def run(args, name, **kwargs):
                commands.append(name)
                if name == 'container-log':
                    raise subprocess.TimeoutExpired(args, 60)
            with patch.object(probe, 'run', side_effect=run), patch.object(probe, 'adb'):
                probe.cleanup()
            self.assertIn('cleanup', commands)
            self.assertTrue(probe.report['cleanupErrors'])

class ImagePermissionsTest(unittest.TestCase):
    def test_parent_directories_cannot_shadow_android_system_with_private_permissions(self):
        from module_ci.redroid import Probe
        with tempfile.TemporaryDirectory() as directory:
            context = Path(directory)
            init = context / 'system/etc/init'
            init.mkdir(parents=True)
            for name in ('system', 'system/etc', 'system/etc/init'):
                (context / name).chmod(0o700)
            rc = init / 'module.rc'
            rc.write_text('on boot\n')
            rc.chmod(0o600)
            Probe.prepare_permissions(context)
            self.assertEqual((context / 'system').stat().st_mode & 0o777, 0o755)
            self.assertEqual(init.stat().st_mode & 0o777, 0o755)
            self.assertEqual(rc.stat().st_mode & 0o777, 0o644)

    def test_conflicting_container_is_left_untouched(self):
        from module_ci.redroid import Probe
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as directory:
            probe = Probe(Path(directory))
            calls = []
            def run(args, name, **kwargs):
                calls.append(name)
                if name == 'stock-start':
                    raise RuntimeError('name already used')
            with patch.object(probe, 'run', side_effect=run), patch.object(probe, 'adb'):
                with self.assertRaises(RuntimeError):
                    probe.start('example', 'stock')
                probe.cleanup()
            self.assertNotIn('cleanup', calls)
