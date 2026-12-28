"""The permission to attempt a repair and the post-build review require distinct evidence."""
from dataclasses import replace
import os
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from module_ci import command
from module_ci.contract import Context
from module_ci.flow import Pipeline
from tests.test_runner import ENV
from tests.test_flow import PROFILE


class RepairTests(TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = root = Path(temp.name)
        self.git('init', '-q', '-b', 'owner/check')
        self.git('config', 'user.name', 'Test')
        self.git('config', 'user.email', 'test@example.invalid')
        (root/'src').mkdir()
        (root/'src/App.kt').write_text('before\n')
        (root/'workflow.yml').write_text('protected\n')
        self.git('add', '.')
        self.git('commit', '-qm', 'Base')
        self.head = self.git('rev-parse', 'HEAD')
        self.enterContext(patch.dict(os.environ, dict(ENV, OPERATION='adapt', GITHUB_SHA=self.head), clear=True))
        self.enterContext(patch.object(command, 'ARTIFACT', root/'artifacts'))
        self.profile = dict(PROFILE, repair=dict(prompt='prompt.md', files=[], directories=['src'], allowExplicitUrl=False))
        self.ctx = ctx = Context(root/'input', root/'input', self.profile)
        self.run_info = command.admission(self.profile)
        apk = ctx.write('test.apk', ['original'])
        self.candidate = dict(identity=dict(packageName='org.test.app', versionCode=1, apkFiles=[
                dict(role='base', sha256=apk['sha256'])]), signerSha256='a'*64, versionName='1',
                abi='arm64-v8a', bundle=ctx.write('bundle.json', {'apks':[apk]}))
        self.app = SimpleNamespace(
            check=lambda ctx, data: dict(candidate='incompatible', regression='passed', reason='NO_MATCH',
                                         report=ctx.write('static.json', {}), checkKey='b'*64),
            outcome=lambda ctx, state: {},
            planRepair=Mock(return_value=dict(eligible=True, context=ctx.write('context.json', {'build':1}))),
            reviewPatch=Mock(side_effect=self.review))
        self.flow = Pipeline(ctx, self.app, self.run_info)
        self.state = self.flow.prepare(self.candidate, 'source')
        self.plan = root/'artifacts/result/repair'

    def git(self, *args):
        return subprocess.check_output(['git', *args], cwd=self.root, text=True).strip()

    def review(self, ctx, data):
        self.assertEqual(self.candidate, data['candidate'])
        self.assertEqual({'build':1}, ctx.read(data['context']))
        self.assertEqual({'build':2}, ctx.read(data['checkReport']))
        self.assertIn('after', ctx.verify(data['diff']).read_text())
        return dict(passed=True, reason='REVIEWED', report=ctx.write('review.json', {}))

    def verdict(self):
        os.environ['STATE_SHA'] = command.handoff(self.ctx, 'state.json', self.state)['sha256']
        out = self.root/'output'
        ok = command.judge(self.flow, out)
        return ok, dict(line.split('=', 1) for line in out.read_text().splitlines())

    def test_no_automatic_repair_for_untrusted_modes_or_failed_regression(self):
        for operation in ('verify', 'track'):
            flow = Pipeline(self.ctx, self.app, replace(self.run_info, operation=operation))
            self.assertIsNone(flow.plan_repair(self.state))
        for verdict in ('rejected', 'unavailable', 'verified'):
            self.assertIsNone(self.flow.plan_repair(dict(self.state, verdict=verdict)))
        for changed in [dict(origin='reused'), dict(phase='probe'),
                        dict(check=dict(self.state['check'], regression='failed'))]:
            with self.assertRaises(ValueError):
                self.flow.plan_repair(dict(self.state, **changed))
        self.app.planRepair.assert_not_called()

    def test_known_build_stops_before_any_managed_job(self):
        self.app.planRepair.return_value = dict(eligible=False, reason='KNOWN_BUILD')
        ok, values = self.verdict()
        self.assertFalse(ok)
        self.assertEqual('false', values['eligible'])
        self.assertNotIn('repair_sha', values)
        self.assertFalse(self.plan.exists())
        result = self.ctx.read(self.ctx.ref('result.json'))
        self.assertEqual(('blocked', 'KNOWN_BUILD'), (result['repair'], result['reason']))

    def test_runtime_rejection_uses_the_judged_proof(self):
        state = dict(self.state, phase='judge', check=dict(self.state['check'], candidate='matched'),
                     proof=self.ctx.write('rejection.json', {}))
        self.assertTrue(self.flow.plan_repair(state)['eligible'])
        self.assertEqual(state['proof'], self.app.planRepair.call_args.args[1]['proof'])

    def test_review_checks_plan_run_candidate_patch_and_actual_paths(self):
        from module_ci.review import review
        ok, values = self.verdict()
        self.assertTrue(ok)
        self.assertEqual('true', values['eligible'])
        self.assertEqual('check', self.app.planRepair.call_args.args[1]['phase'])
        source = self.root/'src/App.kt'
        source.write_text('after\n')
        diff = self.root/'change.patch'
        diff.write_text(self.git('diff', 'HEAD')+'\n')
        source.write_text('before\n')
        report = self.root/'new-check.json'
        report.write_text('{"build":2}')
        def check():
            return review(self.profile, self.app, self.root, self.plan, values['repair_sha'], diff, report)
        self.assertEqual('REVIEWED', check()['reason'])
        self.assertEqual('before\n', source.read_text())
        with patch.dict(os.environ, GITHUB_RUN_ID='22'), self.assertRaises(ValueError):
            check()
        with patch.dict(os.environ, GITHUB_ACTOR='other'), self.assertRaises(ValueError):
            check()
        self.app.reviewPatch.side_effect = lambda ctx, data: dict(
            passed=False, reason='UNSAFE_CHANGE', report=ctx.write('review.json', {}))
        with self.assertRaisesRegex(ValueError, 'UNSAFE_CHANGE'):
            check()
        source.unlink()
        source.symlink_to('../workflow.yml')
        diff.write_text(self.git('diff', 'HEAD')+'\n')
        with self.assertRaisesRegex(ValueError, 'regular'):
            check()
        source.unlink()
        source.write_text('before\n')
        (self.root/'workflow.yml').write_text('changed\n')
        diff.write_text(self.git('diff', 'HEAD')+'\n')
        with self.assertRaisesRegex(ValueError, 'outside'):
            check()
        (self.plan/'context.json').write_text('{}')
        with self.assertRaisesRegex(ValueError, 'changed'):
            check()
        self.assertEqual(2, self.app.reviewPatch.call_count)
