import unittest
from module_ci.adaptation import model_settings, review_paths, candidate_input_digest


class AdaptationTest(unittest.TestCase):
    def test_default_and_explicit_model(self):
        self.assertEqual(model_settings('', ''), ('gpt-6.3-astra', 'xhigh'))
        self.assertEqual(model_settings('gpt-6.2-sol', 'high'), ('gpt-6.2-sol', 'high'))
        for values in [('model\nother', 'high'), ('valid', 'arbitrary')]:
            with self.assertRaises(ValueError):
                model_settings(*values)

    def test_profile_cannot_grant_access_to_control_or_evidence_files(self):
        policy = dict(files=['.github/workflows/test.yml', 'ci/adapter.py', 'compatibility/history.json',
                             'scripts/ci/test.py'], directories=['app/src/main'])
        review_paths(policy, ['app/src/main/java/Sample.java'])
        for name in policy['files'] + ['app/src/main/../build.gradle', 'app/src/main-other/Source.java']:
            with self.assertRaises(ValueError):
                review_paths(policy, [name])

    def test_checkpoint_identity_includes_ordered_splits(self):
        base = dict(role='base', sha256='a'*64)
        one = dict(role='split', sha256='b'*64)
        two = dict(role='split', sha256='c'*64)
        report = dict(identity=dict(apkSha256='a'*64))
        self.assertEqual(candidate_input_digest(report), 'a'*64)
        self.assertNotEqual(candidate_input_digest(dict(report, apkFiles=[base,one,two])),
                            candidate_input_digest(dict(report, apkFiles=[base,two,one])))
