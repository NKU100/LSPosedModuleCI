import os
import tempfile
import unittest
from pathlib import Path

from module_ci.contract import Context, Fault, invoke, loads, message, verify_response, validate


class InterfaceTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.ctx = Context(self.root, self.root, {'appId': 'sample'})

    def test_duplicate_keys_and_nonfinite_numbers_fail(self):
        for raw in ['{"op":"check","op":"build"}', '{"version":NaN}', '[Infinity]']:
            with self.assertRaises(ValueError):
                loads(raw)

    def test_reject_invalid_files_and_changed_bytes(self):
        ref = self.ctx.write('reports/sample.json', {'ok': True})
        self.assertEqual(self.ctx.read(ref), {'ok': True})
        (self.root / 'reports/sample.json').write_text('{}')
        with self.assertRaises(ValueError):
            self.ctx.read(ref)
        (self.root / 'alias').symlink_to('reports')
        for bad in ('../secret', 'alias/sample.json', '/etc/hosts', 'a//b', './report', 'reports/..', 'a\\b'):
            with self.subTest(path=bad), self.assertRaises(ValueError):
                self.ctx.file(bad)

    def test_response_must_echo_same_operation_and_request_id(self):
        req = message('sample', 'resolve', {'source': 'latest'})
        result = invoke(req, self.ctx, {'resolve': lambda c, _: {
            'url': 'https://example.test/a.apk', 'sourcePolicy': c.write('source.json', {})}})
        self.assertEqual(verify_response(req, result)['url'], 'https://example.test/a.apk')
        for extra in [dict(requestId='other'), dict(appId='x'), dict(op='build'),
                      dict(protocol=2), dict(surprise=True), dict(error={'kind':'invalid', 'code':'BAD'})]:
            with self.assertRaises(ValueError):
                verify_response(req, dict(result, **extra))

    def test_errors_are_separate_from_business_outcomes(self):
        def outage(ctx, data):
            raise Fault('unavailable', 'OFFLINE')
        req = message('sample', 'resolve', {'source': 'latest'})
        result = invoke(req, self.ctx, {'resolve': outage})
        self.assertEqual(result['error'], dict(kind='unavailable', code='OFFLINE'))
        with self.assertRaises(Fault):
            verify_response(req, result)

    def test_no_module_or_override_on_static_request(self):
        for op, data in [('check', {'module': {}}), ('resolve', {'source': 'latest', 'script':'x'}),
                         ('resolve', {'source': 'explicit', 'url': 'http://example.test'}),
                         ('unknown', {})]:
            with self.assertRaises(ValueError):
                message('sample', op, data)

    def test_missing_or_escaping_output_rejected(self):
        req = message('sample', 'resolve', {'source': 'latest'})
        with self.assertRaises((ValueError, OSError)):
            invoke(req, self.ctx, {'resolve': lambda c, _: {
                'url': 'https://test.test/apk', 'sourcePolicy': {'path': 'x', 'sha256': 'a'*64}}})
