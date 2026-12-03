"""One-click update: downloads the installer, checks size + sha256, starts it silently and quits Moosi."""
import hashlib
import io
import json
import unittest
from unittest import mock

from jc import updater, __version__


def release(blob, tag="v99.0.0", digest=None):
    return {"tag_name": tag, "assets": [{"name": "Moosi-Setup.exe", "size": len(blob),
            "browser_download_url": f"{updater.REPOSITORY}/releases/download/{tag}/Moosi-Setup.exe",
            "digest": digest if digest is not None else "sha256:" + hashlib.sha256(blob).hexdigest()}]}


class R(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class UpdaterInstallTest(unittest.TestCase):
    def run_it(self, blob, digest=None):
        rel = release(blob, digest=digest)
        opened = lambda req, timeout=0: R(json.dumps(rel).encode() if "api.github" in req.full_url else blob)
        quit_ = mock.Mock()
        with mock.patch("urllib.request.urlopen", opened), mock.patch("sys.platform", "win32"), \
                mock.patch("subprocess.Popen") as pop, mock.patch("time.sleep"):
            updater.download_and_install(quit_)
        return pop, quit_

    def test_installs_silently_and_quits(self):
        pop, quit_ = self.run_it(b"MZ" + b"x" * 5000)
        args = pop.call_args[0][0]
        self.assertIn("/SILENT", args)
        self.assertIn("/CLOSEAPPLICATIONS", args)
        quit_.assert_called_once()
        self.assertEqual(updater.STATUS["phase"], "install")

    def test_bad_checksum_aborts(self):
        pop, quit_ = self.run_it(b"MZ" + b"y" * 100, digest="sha256:" + "0" * 64)
        pop.assert_not_called()
        quit_.assert_not_called()
        self.assertEqual(updater.STATUS["phase"], "error")
        self.assertIn("Prüfsumme", updater.STATUS["error"])


if __name__ == "__main__":
    unittest.main()
