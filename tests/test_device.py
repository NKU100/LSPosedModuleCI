import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from module_ci.device import installed_hashes, module_state


class DeviceTest(unittest.TestCase):
    def test_module_must_be_enabled_in_scope_for_the_correct_user(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / 'state.db'
            with sqlite3.connect(path) as db:
                db.executescript("""
                    create table modules_state(module_pkg_name text,user_id integer,enabled integer);
                    create table scope(module_pkg_name text,user_id integer,app_pkg_name text);
                    insert into modules_state values('org.demo', 10, 1);
                    insert into scope values('org.demo', 10, 'app');
                """)
                self.assertEqual(module_state(path, 'org.demo'), (False, []))
                db.execute("insert into modules_state values('org.demo', 0, 1)")
                db.execute("insert into scope values('org.demo', 0, 'correct')")
                db.commit()
                self.assertEqual(module_state(path, 'org.demo'), (True, ['correct']))
                db.execute("insert into modules_state values('org.demo', 0, 0)")
                db.commit()
                with self.assertRaises(ValueError):
                    module_state(path, 'org.demo')

    def test_exact_device_installation_does_not_trust_version_code(self):
        def shell(*args):
            if args[0] == 'pm':
                return 'package:/data/app/hash/pkg/base.apk\npackage:/data/app/hash/pkg/split.apk'
            if args[0] == 'sha256sum':
                return ('b' if args[1].endswith('split.apk') else 'a') * 64 + '  ' + args[1]
        apk_files = [{'role':'base','sha256':'a'*64}, {'role':'split','sha256':'b'*64}]
        self.assertEqual(installed_hashes(shell, 'test.pkg', apk_files)['baseApkSha256'], 'a'*64)
        apk_files[0]['sha256'] = 'f'*64
        with self.assertRaises(ValueError):
            installed_hashes(shell, 'test.pkg', apk_files)

    def test_install_verifies_every_input_before_touching_device(self):
        from module_ci.contract import Context
        from module_ci.device import install
        with TemporaryDirectory() as tmp:
            ctx = Context(Path(tmp), Path(tmp), {})
            host = ctx.write('base.apk', [1])
            bundle = ctx.write('bundle.json', dict(apks=[host]))
            state = dict(candidate={'bundle':bundle}, build=dict(module=ctx.write('module.apk', [2])))
            ctx.file('base.apk').write_text('untrusted')
            with self.assertRaises(ValueError):
                install(ctx, None, state)
