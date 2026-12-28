from contextlib import contextmanager
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock

from module_ci.download import fetch, ApkDigestMismatch, TruncatedDownload


class TransferTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.cache = Path(temp.name)
        self.payload = b'fixture'
        self.digest = sha256(self.payload).hexdigest()
        self.remote = dict(content_length=7, last_modified='', etag='"1"')
        self.url = 'https://example.invalid/file.apk'
        self.headers = {'Content-Length':'7', 'ETag':'"1"'}

    @contextmanager
    def response(self):
        response = BytesIO(self.payload)
        response.headers = self.headers
        yield response

    def test_verified_atomic_cache_hit_needs_no_get(self):
        result = fetch(self.url, self.cache, self.digest, self.remote, self.response)
        self.assertEqual(result[0].read_bytes(), self.payload)
        unopened = Mock(side_effect=AssertionError)
        self.assertTrue(fetch(self.url, self.cache, self.digest, self.remote, unopened)[2])
        result[0].write_bytes(b'changed')
        self.assertFalse(fetch(self.url, self.cache, self.digest, self.remote, self.response)[2])

    def test_mismatched_headers_incomplete_and_corrupt_files_do_not_enter_cache(self):
        for body, etag, error in [(b'fixture','"2"',ValueError),(b'short','"1"',TruncatedDownload),
                                  (b'changed','"1"',ApkDigestMismatch)]:
            self.payload, self.headers['ETag'] = body, etag
            with self.subTest(body=body), self.assertRaises(error):
                fetch(self.url,self.cache,self.digest,self.remote,self.response)
            self.assertFalse(list(self.cache.iterdir()))
