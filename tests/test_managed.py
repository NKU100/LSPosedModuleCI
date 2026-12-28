import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from module_ci import managed


class ManagedAccountTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.temp = Path(tmp.name).resolve()
        self.home = self.temp / 'test-auth'
        self.token = json.dumps({'auth_mode':'chatgpt','tokens':{'refresh_token':'only-fake-data'}})
        self.env = dict(RUNNER_TEMP=str(self.temp), CODEX_HOME=str(self.home),
                        GITHUB_REPOSITORY='owner/module', GITHUB_REPOSITORY_OWNER='owner',
                        GITHUB_EVENT_NAME='workflow_dispatch', GITHUB_REF='refs/heads/main',
                        GITHUB_ACTOR='owner', GITHUB_TRIGGERING_ACTOR='owner')

    def test_restore_persist_and_cleanup_only_in_calling_repository(self):
        managed.restore(dict(self.env, CODEX_AUTH_JSON=self.token))
        file = self.home / 'auth.json'
        self.assertEqual(file.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.home.stat().st_mode & 0o777, 0o700)
        updated = self.token.replace('only-fake-data', 'updated-fake-data')
        file.write_text(updated)
        with patch.object(subprocess, 'run') as run:
            managed.persist(dict(self.env, GH_TOKEN='test-scope'))
            args = run.call_args
            self.assertEqual(args.args[0], ['gh','secret','set','CODEX_AUTH_JSON','--repo','owner/module',
                                            '--env','codex-managed-auth'])
            self.assertEqual(json.loads(args.kwargs['input']), json.loads(updated))
            self.assertTrue(args.kwargs['check'])
        managed.remove(self.env)
        self.assertFalse(file.exists())

    def test_declines_wrong_actor_ref_or_unrelated_login(self):
        for data in [dict(GITHUB_TRIGGERING_ACTOR='outsider'), dict(GITHUB_ACTOR='stranger'),
                     dict(GITHUB_REF='refs/heads/other'), dict(GITHUB_EVENT_NAME='pull_request'),
                     dict(GITHUB_REPOSITORY='another/module'), dict(CODEX_AUTH_JSON='{}'),
                     dict(CODEX_HOME=str(self.temp.parent / 'not-a-runner'))]:
            with self.subTest(changes=list(data)), self.assertRaises(ValueError):
                managed.restore({**self.env,'CODEX_AUTH_JSON':self.token,**data})
        self.assertFalse(self.home.exists())

    def test_refuses_existing_authentication_paths_and_writes_to_links(self):
        self.home.mkdir()
        target = self.temp / 'other'
        target.write_text(self.token)
        (self.home / 'auth.json').symlink_to(target)
        with self.assertRaises((OSError, ValueError)):
            managed.restore(dict(self.env, CODEX_AUTH_JSON=self.token))
        with self.assertRaises((OSError, ValueError)), patch.object(subprocess, 'run') as run:
            managed.persist(dict(self.env, GH_TOKEN='test-scope'))
        run.assert_not_called()
        self.assertEqual(target.read_text(), self.token)
