"""Google Drive et OneDrive : les cas de drive_cases.py, devant un faux service (`fake_drive`, `fake_onedrive`), chacun
dans un processus à part — il change de dossier personnel, d'espace de montage et de bus."""

import os
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import fake_drive  # noqa: E402


class DriveProcessTest(unittest.TestCase):
    def test_cases(self):
        self.go("google")

    def test_onedrive_cases(self):
        self.go("onedrive")

    def go(self, service: str):
        if why := fake_drive.missing():
            self.skipTest(why)
        r = subprocess.run(["dbus-run-session", "--", sys.executable, "-m", "unittest", "drive_cases"], cwd=HERE,
                           env=dict(os.environ, LANGUAGE="fr", ODYSSEUS_CLOUD=service), capture_output=True, text=True,
                           timeout=300)
        self.assertEqual(r.returncode, 0, (r.stdout + r.stderr)[-6000:])


if __name__ == "__main__":
    unittest.main()
