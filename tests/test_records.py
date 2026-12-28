from pathlib import Path
import tempfile
import unittest

from module_ci.contract import Context, digest
from module_ci.records import proposal, apply, input_digest


class RecordsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.checkout = self.root / 'checkout'
        self.data = self.checkout / 'compatibility'
        self.data.mkdir(parents=True)
        self.table = self.data / 'versions.json'
        self.table.write_text('[1]')
        self.ctx = Context(self.root, self.root, dict(records=dict(
            files=['compatibility/versions.json'], directories=['compatibility/evidence'],
            invalidateOnRecheck=True)))
        self.after = self.ctx.write('blobs/next.json', [1,2])
        self.change = dict(path='compatibility/versions.json', beforeSha256=digest(self.table),
                           after=self.after)

    def test_proposal_uses_an_isolated_copy(self):
        def record(folder):
            (folder/'versions.json').write_text('[1,2]')
        changes = proposal(self.ctx, self.data, record)
        self.assertEqual(self.table.read_text(), '[1]')
        self.assertEqual(len(changes), 1)
        self.assertEqual(apply(self.ctx, self.checkout, 'register', changes), ['compatibility/versions.json'])
        self.assertEqual(self.table.read_text(), '[1,2]')

    def test_no_partial_write_on_wrong_old_or_new_bytes_or_path(self):
        for invalid in [dict(path='compatibility/evidence/../../.git/config'),
                        dict(path='compatibility/evidence-other/one.json'),
                        dict(path='.github/workflows/hack.yml'), dict(beforeSha256='a' * 64),
                        dict(after=None), dict(after={**self.after, 'sha256':'a'*64})]:
            with self.assertRaises(ValueError):
                apply(self.ctx, self.checkout, 'register', [dict(self.change, **invalid)])
            self.assertEqual(self.table.read_text(), '[1]')
        with self.assertRaises(ValueError):
            apply(self.ctx, self.checkout, 'register', [self.change, self.change])

    def test_invalidation_only_deletes_one_existing_evidence_file(self):
        with self.assertRaises(ValueError):
            apply(self.ctx, self.checkout, 'invalidate', [dict(self.change, after=None)])
        proof = self.data / 'evidence/one.json'
        proof.parent.mkdir()
        proof.write_text('[]')
        deletion = dict(path='compatibility/evidence/one.json', beforeSha256=digest(proof), after=None)
        apply(self.ctx, self.checkout, 'invalidate', [deletion])
        self.assertFalse(proof.exists())
        self.assertTrue(self.table.exists())

    def test_changed_probe_or_fixture_invalidates_reuse_but_record_does_not(self):
        app = self.checkout / 'app/src'
        app.mkdir(parents=True)
        asset = app / 'sample.mp4'
        asset.write_bytes(b'first')
        src = ['app/src']
        first = input_digest(self.checkout, src)
        self.table.write_text('[2]')
        self.assertEqual(first, input_digest(self.checkout, src))
        asset.write_bytes(b'changed')
        self.assertNotEqual(first, input_digest(self.checkout, src))
        asset.unlink()
        (app / 'linked').symlink_to(self.table)
        with self.assertRaises(ValueError):
            input_digest(self.checkout, src)
