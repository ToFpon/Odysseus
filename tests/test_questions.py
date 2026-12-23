"""Une question reste ouverte pendant que les fichiers changent : les cas de question_cases.py, dans un processus à part
(autre dossier personnel, autre corbeille, son propre bus : voir test_undo_audit).

    dbus-run-session -- python3.12 -m unittest tests.test_questions
"""

import os
import re
import shutil
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))


class QuestionProcessTest(unittest.TestCase):
    def run_cases(self, name: str):
        cmd = [sys.executable, "-W", "ignore", "-m", "unittest", "-v", "question_cases." + name]
        if shutil.which("dbus-run-session"):
            cmd = ["dbus-run-session", "--"] + cmd
        r = subprocess.run(cmd, cwd=HERE, capture_output=True, text=True, timeout=300)
        out = r.stdout + r.stderr
        self.assertEqual(r.returncode, 0, out[-6000:])
        if "skipped" in out:
            print("\n" + "\n".join(line for line in out.splitlines() if "skipped" in line))


with open(os.path.join(HERE, "question_cases.py"), encoding="utf-8") as cases:
    for case in re.findall(r"^class (\w+Test)\(", cases.read(), re.M):       # toutes : deux étaient oubliées ici
        setattr(QuestionProcessTest, f"test_{case}", lambda self, name=case: self.run_cases(name))


if __name__ == "__main__":
    unittest.main()
