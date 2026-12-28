import unittest
from dataclasses import replace

from module_ci.policy import Run, decision, repair_allowed


PROFILE = dict(reuse='scheduled', records=dict(invalidateOnRecheck=True),
               checks=dict(allowMissingHistorical=True), repair=dict(allowExplicitUrl=False))


class PolicyTests(unittest.TestCase):
    def setUp(self):
        self.scheduled = Run('adapt', 'schedule', 'refs/heads/main', 'owner/mod', 'owner', 'owner')

    def test_only_clean_official_schedule_may_skip_build(self):
        run = self.scheduled
        self.assertTrue(run.reusable(PROFILE))
        for fields in [dict(operation='verify'), dict(event='workflow_dispatch'),
                       dict(ref='refs/heads/other'), dict(actor='other'), dict(rerunner='other'),
                       dict(url='https://cdn.test/example.apk'), dict(force=True),
                       dict(mode='checkpoint'), dict(mode='artifact'), dict(module_run_id='99'),
                       dict(pending=True)]:
            with self.subTest(fields=fields):
                self.assertFalse(replace(run, **fields).reusable(PROFILE))
        self.assertFalse(run.reusable(dict(PROFILE, reuse='never')))

    def test_verify_and_track_cannot_start_a_model(self):
        for op in ['verify', 'track']:
            self.assertFalse(repair_allowed(replace(self.scheduled, operation=op), PROFILE, 'incompatible'))
        for result in ('rejected', 'unavailable', 'invalid', 'verified'):
            self.assertFalse(repair_allowed(self.scheduled, PROFILE, result))
        self.assertTrue(repair_allowed(self.scheduled, PROFILE, 'incompatible'))
        self.assertFalse(repair_allowed(replace(self.scheduled, url='https://a.b/x'), PROFILE, 'incompatible'))
        self.assertFalse(repair_allowed(replace(self.scheduled, actor='other'), PROFILE, 'incompatible'))

    def test_only_authorized_fresh_evidence_can_change_history(self):
        run = replace(self.scheduled, operation='track')
        self.assertEqual(run.mutation(PROFILE, 'verified', 'fresh'), 'register')
        self.assertIsNone(run.mutation(PROFILE, 'verified', 'reused'))
        self.assertIsNone(run.mutation(PROFILE, 'rejected', 'fresh'))
        for field in [dict(operation='verify'), dict(url='https://x.y/z'), dict(pending=True),
                      dict(ref='refs/heads/fix'), dict(event='pull_request'), dict(rerunner='a')]:
            self.assertIsNone(replace(run, **field).mutation(PROFILE, 'verified', 'fresh'))
        manual = replace(run, event='workflow_dispatch', force=True)
        self.assertEqual(manual.mutation(PROFILE, 'rejected', 'fresh'), 'invalidate')
        self.assertIsNone(manual.mutation(PROFILE, 'unavailable', 'none'))
        self.assertIsNone(manual.mutation(dict(PROFILE, records=None), 'verified', 'fresh'))

    def test_invalid_modes_or_unconfigured_capabilities_stop(self):
        for fields in [dict(operation='autofix'), dict(module_artifact='x'),
                       dict(module_run_id='a'), dict(mode='x'), dict(url='http://foo.com'),
                       dict(operation='track', actor='random'), dict(operation='track', url='https://host/x'),
                       dict(operation='verify', mode='checkpoint')]:
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                replace(self.scheduled, **fields).validate(PROFILE)
        with self.assertRaises(ValueError):
            self.scheduled.validate(dict(PROFILE, repair=None))
        with self.assertRaises(ValueError):
            replace(self.scheduled, operation='track').validate(dict(PROFILE, records=None))

    def test_regression_failure_precedes_incompatibility(self):
        for candidate in ('matched', 'incompatible'):
            self.assertEqual(decision(PROFILE, candidate, 'failed'), 'rejected')
            self.assertEqual(decision(PROFILE, candidate, 'unavailable'), 'unavailable')
        strict = dict(PROFILE, checks=dict(allowMissingHistorical=False))
        self.assertEqual(decision(strict, 'matched', 'partial'), 'unavailable')
        self.assertEqual(decision(PROFILE, 'matched', 'partial'), 'matched')
        self.assertEqual(decision(PROFILE, 'incompatible', 'passed'), 'incompatible')
        with self.assertRaises(ValueError):
            decision(PROFILE, 'matched', 'unknown')
