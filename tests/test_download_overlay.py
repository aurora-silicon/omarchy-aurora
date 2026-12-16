import importlib.util
import io
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import call, patch
from urllib.error import HTTPError

SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'
spec = importlib.util.spec_from_file_location('overlay', SCRIPTS / 'download-overlay.py')
overlay = importlib.util.module_from_spec(spec)
with patch.object(sys, 'path', [str(SCRIPTS), *sys.path]):
    spec.loader.exec_module(overlay)

URL = 'https://example.org/releases/download/testing-20261216.116/package.pkg.tar.zst'


def failure(code):
    return HTTPError(URL, code, 'test error', {}, io.BytesIO())


class OverlayDownloadTests(unittest.TestCase):
    @patch('time.sleep')
    @patch('urllib.request.urlopen')
    def test_gateway_errors_retry_the_same_asset(self, request, sleep):
        request.side_effect = [failure(504), failure(502), io.BytesIO(b'asset')]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'package'
            overlay.fetch(URL, path, 5)
            self.assertEqual(path.read_bytes(), b'asset')
        self.assertEqual(request.call_args_list, [call(URL, timeout=90)] * 3)
        self.assertEqual(sleep.call_args_list, [call(2), call(4)])

    @patch('time.sleep')
    @patch('urllib.request.urlopen')
    def test_repeated_outage_and_missing_assets_fail(self, request, sleep):
        for code, attempts in [(503, 3), (404, 1)]:
            with self.subTest(code=code):
                request.reset_mock()
                sleep.reset_mock()
                request.side_effect = [failure(code) for _ in range(attempts)]
                with self.assertRaises(HTTPError) as caught:
                    overlay.open_asset(URL)
                self.addCleanup(caught.exception.close)
                self.assertEqual(caught.exception.code, code)
                self.assertEqual(request.call_count, attempts)
                self.assertEqual(sleep.call_count, attempts - 1)

    @patch('time.sleep')
    @patch('urllib.request.urlopen')
    def test_stalled_connections_restart_the_asset(self, request, sleep):
        class Stalls(io.BytesIO):
            def read(self, size=-1):
                if self.tell():
                    raise TimeoutError('The read operation timed out')
                return super().read(2)
        # Image run 49877383166: the status line timed out; a body may stall too.
        request.side_effect = [TimeoutError('The read operation timed out'), Stalls(b'asset'), io.BytesIO(b'asset')]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'package'
            overlay.fetch(URL, path, 5)
            self.assertEqual(path.read_bytes(), b'asset')
        self.assertEqual(request.call_args_list, [call(URL, timeout=90)] * 3)
        self.assertEqual(sleep.call_args_list, [call(2), call(4)])
        request.reset_mock()
        request.side_effect = [ConnectionResetError(), TimeoutError(), TimeoutError()]
        with tempfile.TemporaryDirectory() as tmp, self.assertRaises(TimeoutError):
            overlay.fetch(URL, Path(tmp) / 'package', 5)
        self.assertEqual(request.call_count, 3)
        request.reset_mock()
        request.side_effect = [failure(404)]
        with tempfile.TemporaryDirectory() as tmp, self.assertRaises(HTTPError) as caught:
            overlay.fetch(URL, Path(tmp) / 'package', 5)
        self.addCleanup(caught.exception.close)
        self.assertEqual(request.call_count, 1)

    @patch('urllib.request.urlopen')
    def test_oversized_asset_is_not_retried(self, request):
        request.return_value = io.BytesIO(b'too large')
        with tempfile.TemporaryDirectory() as tmp, self.assertRaisesRegex(ValueError, 'bound'):
            overlay.fetch(URL, Path(tmp) / 'package', 4)
        request.assert_called_once_with(URL, timeout=90)
