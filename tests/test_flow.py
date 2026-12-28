import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

from module_ci.contract import Context, Fault
from module_ci.flow import Pipeline
from module_ci.policy import Run

PROFILE = dict(protocol=1, appId='sample', packageName='org.test.app', signers=['a' * 64],
               module=dict(packageName='org.test.module', label='Example'),
               checks=dict(allowMissingHistorical=False), evidence='summary', reuse='scheduled',
               records=dict(files=['records.json'], directories=['records'], invalidateOnRecheck=True),
               repair=None)


class FlowTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.ctx = Context(self.root, self.root, PROFILE)
        self.run_info = Run('track', 'schedule', 'refs/heads/main', 'owner/app', 'owner', 'owner')
        self.host = self.ctx.write('test.apk', ['test-only bytes'])
        self.candidate = dict(
            identity=dict(packageName='org.test.app', versionCode=7, apkFiles=[
                dict(role='base', sha256=self.host['sha256'])]), signerSha256='a'*64,
            versionName='7', abi='arm64-v8a',
            bundle=self.ctx.write('bundle.json', {'apks':[self.host]}))
        self.regression = 'passed'
        self.matched = 'matched'
        self.warm = True
        self.app = SimpleNamespace(check=self.check, lookup=self.lookup, build=self.build)

    def check(self, c, payload):
        return dict(candidate=self.matched, regression=self.regression, checkKey='b'*64,
                    reason='TEST', report=c.write('static.json', {'tested': payload['candidate']['identity']}))

    def lookup(self, c, payload):
        if not self.warm:
            return {'hit': False}
        return dict(hit=True, recordId='original', proof=c.write('proof.json', {'reuseKey':payload['reuseKey']}))

    def build(self, c, payload):
        self.assertEqual(c.read(payload['checkReport'])['tested'], self.candidate['identity'])
        return {'module': c.write('module.apk', ['module'])}

    def prepare(self, **kw):
        return Pipeline(self.ctx, self.app, replace(self.run_info, **kw)).prepare(self.candidate, 'c'*64)

    def test_reused_record_skips_module_and_device_after_static_check(self):
        state = self.prepare()
        self.assertTrue((self.root / 'static.json').exists())
        self.assertFalse((self.root / 'module.apk').exists())
        self.assertEqual((state['verdict'], state['origin']), ('verified', 'reused'))
        self.assertNotIn('build', state)

    def test_manual_run_builds_even_when_archive_exists(self):
        state = self.prepare(event='workflow_dispatch')
        self.assertFalse((self.root / 'proof.json').exists())
        self.assertEqual(self.ctx.read(state['build']['module']), ['module'])

    def test_no_static_match_or_failed_regression_cannot_build(self):
        self.matched = 'incompatible'
        self.assertEqual(self.prepare()['verdict'], 'incompatible')
        self.regression = 'failed'
        self.assertEqual(self.prepare()['verdict'], 'rejected')
        self.assertFalse((self.root / 'module.apk').exists())
        self.assertFalse((self.root / 'proof.json').exists())

    def test_swapped_apk_and_signer_are_rejected_before_check(self):
        self.candidate['signerSha256'] = 'f' * 64
        with self.assertRaises(ValueError):
            self.prepare()
        self.candidate['signerSha256'] = 'a' * 64
        (self.root / 'test.apk').write_bytes(b'changed')
        with self.assertRaises(ValueError):
            self.prepare()
        self.assertFalse((self.root / 'static.json').exists())

    def test_off_on_and_judgment_bind_same_module_and_baseline(self):
        self.warm = False
        state = self.prepare()
        def probe(c, payload):
            phase = payload['phase']
            if phase == 'on':
                self.assertEqual(c.read(payload['baseline']), {'enabled':False})
            return {'observations': c.write(phase + '.json', {'enabled':phase == 'on'})}
        def judge(c, payload):
            self.assertEqual(c.read(payload['baseline']), {'enabled':False})
            self.assertEqual(c.read(payload['enabled']), {'enabled':True})
            return dict(verdict='verified', reason='PASS', proof=c.write('accepted.json', {'ok':True}))
        self.app.probe = probe
        self.app.judge = judge
        pipeline = Pipeline(self.ctx, self.app, self.run_info)
        device = SimpleNamespace(ensure=lambda phase: {'enabled':phase=='on'})
        runtime = pipeline.probe(state, device)
        self.assertEqual(pipeline.judge(state, runtime)['verdict'], 'verified')
        (self.root / 'module.apk').write_bytes(b'different')
        with self.assertRaises(ValueError):
            pipeline.judge(state, runtime)
