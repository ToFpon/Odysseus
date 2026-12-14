"""Tests de la détection du terminal par défaut et du dossier de travail passé au lancement."""

import os
import shutil
import stat
import sys
import tempfile
import unittest
from unittest import mock

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from odysseus.settings import settings  # noqa: E402
from odysseus.ui import actions_files as af  # noqa: E402


def _make_exec(folder: str, name: str) -> str:
    path = os.path.join(folder, name)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("#!/bin/sh\nexit 0\n")
    os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)
    return path


class TerminalDetectionTest(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.saved_term = settings.data.get("terminal", "")
        settings.data["terminal"] = ""

    def tearDown(self):
        settings.data["terminal"] = self.saved_term
        shutil.rmtree(self.d, ignore_errors=True)

    def test_explicit_setting_wins_over_desktop_and_env(self):
        custom = _make_exec(self.d, "my-term")
        settings.data["terminal"] = f'"{custom}" --Flag'
        with mock.patch.dict(os.environ, {"TERMINAL": "xterm"}, clear=False), \
                mock.patch.object(af, "_desktop_terminal", return_value="kitty"):
            self.assertEqual(af.find_terminal(), f'"{custom}" --Flag')

    def test_gsettings_follows_active_desktop(self):
        bin_dir = os.path.join(self.d, "bin")
        os.makedirs(bin_dir)
        _make_exec(bin_dir, "kitty")
        _make_exec(bin_dir, "ptyxis")

        values = {
            "org.cinnamon.desktop.default-applications.terminal": "kitty",
            "org.gnome.desktop.default-applications.terminal": "ptyxis",
        }

        class FakeSchema:
            def has_key(self, key):
                return key == "exec"

        class FakeSource:
            def lookup(self, schema_id, _rec):
                return FakeSchema() if schema_id in values else None

        class FakeSettings:
            def __init__(self, schema_id):
                self.schema_id = schema_id

            def get_string(self, _key):
                return values[self.schema_id]

        with mock.patch.dict(os.environ, {"PATH": bin_dir, "XDG_CURRENT_DESKTOP": "X-Cinnamon",
                                          "DESKTOP_SESSION": "cinnamon", "TERMINAL": ""}, clear=False), \
                mock.patch.object(af.Gio.SettingsSchemaSource, "get_default", return_value=FakeSource()), \
                mock.patch.object(af.Gio.Settings, "new", side_effect=FakeSettings):
            self.assertEqual(af.find_terminal(), "kitty")

        with mock.patch.dict(os.environ, {"PATH": bin_dir, "XDG_CURRENT_DESKTOP": "zorin:GNOME",
                                          "DESKTOP_SESSION": "zorin", "TERMINAL": ""}, clear=False), \
                mock.patch.object(af.Gio.SettingsSchemaSource, "get_default", return_value=FakeSource()), \
                mock.patch.object(af.Gio.Settings, "new", side_effect=FakeSettings):
            self.assertEqual(af.find_terminal(), "ptyxis")

    def test_gsettings_preserves_quoted_arguments(self):
        folder = os.path.join(self.d, "Mon projet")
        spaced = os.path.join(self.d, "Mes outils")
        os.mkdir(spaced)
        custom = _make_exec(spaced, "gnome-terminal")
        _make_exec(self.d, "gnome-terminal")
        _make_exec(self.d, "xterm")
        env = {"XDG_CURRENT_DESKTOP": "zorin:GNOME", "DESKTOP_SESSION": "zorin",
               "PATH": self.d, "TERMINAL": "xterm"}
        with mock.patch.dict(os.environ, env), \
                mock.patch.object(af.Gio.SettingsSchemaSource, "get_default"), \
                mock.patch.object(af.Gio.Settings, "new") as new:
            for cmd, expected in [('gnome-terminal --profile "Travail perso"',
                                   ["gnome-terminal", "--profile", "Travail perso"]),
                                  (f'"{custom}"', [custom])]:
                with self.subTest(cmd=cmd):
                    new.return_value.get_string.return_value = cmd
                    term = af.find_terminal()
                    self.assertEqual(af.terminal_open_argv(term, folder),
                                     expected + [f"--working-directory={folder}"])
                    self.assertEqual(af.terminal_command(term, ["./mon script"]),
                                     expected + ["--", "./mon script"])

    def test_kdeglobals_terminal_application(self):
        bin_dir = os.path.join(self.d, "bin")
        cfg_dir = os.path.join(self.d, "cfg")
        os.makedirs(bin_dir)
        os.makedirs(cfg_dir)
        _make_exec(bin_dir, "konsole")
        with open(os.path.join(cfg_dir, "kdeglobals"), "w", encoding="utf-8") as fh:
            fh.write("[General]\nTerminalApplication=konsole.desktop\n")

        with mock.patch.dict(os.environ, {"PATH": bin_dir, "XDG_CONFIG_HOME": cfg_dir,
                                          "XDG_CURRENT_DESKTOP": "KDE", "DESKTOP_SESSION": "plasma",
                                          "TERMINAL": ""}, clear=False):
            self.assertEqual(af.find_terminal(), "konsole")

    def test_local_bin_fallback_when_absent_from_path(self):
        fake_home = os.path.join(self.d, "home")
        local_bin = os.path.join(fake_home, ".local", "bin")
        empty_path = os.path.join(self.d, "empty")
        os.makedirs(local_bin)
        os.makedirs(empty_path)
        kitty_path = _make_exec(local_bin, "kitty")

        with mock.patch.dict(os.environ, {"HOME": fake_home, "PATH": empty_path,
                                          "TERMINAL": "kitty"}, clear=False), \
                mock.patch.object(af, "_desktop_terminal", return_value=None):
            self.assertEqual(af.find_terminal(), "kitty")
            self.assertEqual(af.terminal_open_argv("kitty", "/tmp/dossier"),
                             [kitty_path, "--directory=/tmp/dossier"])

    def test_working_directory_flags_and_alternatives_realpath(self):
        bin_dir = os.path.join(self.d, "bin")
        os.makedirs(bin_dir)
        for name in ("gnome-terminal", "gnome-terminal.wrapper", "ghostty", "kitty",
                     "konsole", "wezterm", "alacritty", "xterm", "xdg-terminal-exec"):
            _make_exec(bin_dir, name)
        alt_ghostty = os.path.join(bin_dir, "alt-ghostty")
        os.symlink(os.path.join(bin_dir, "ghostty"), alt_ghostty)
        alt_gnometerm = os.path.join(bin_dir, "alt-gnometerm")
        os.symlink(os.path.join(bin_dir, "gnome-terminal.wrapper"), alt_gnometerm)

        self.assertNotIn("xdg-terminal-exec", af.TERMINALS)
        folder = "/tmp/mon -dossier"
        with mock.patch.dict(os.environ, {"PATH": bin_dir}, clear=False):
            # Nom conservé tel quel quand déjà dans PATH (attendu par ui_smoke).
            self.assertEqual(af.terminal_command("gnome-terminal", ["bash", "-c", "true"]),
                             ["gnome-terminal", "--", "bash", "-c", "true"])
            self.assertEqual(af.terminal_command("xdg-terminal-exec", ["bash", "-c", "true"]),
                             ["xdg-terminal-exec", "--", "bash", "-c", "true"])
            self.assertEqual(af.terminal_open_argv("gnome-terminal", folder),
                             ["gnome-terminal", f"--working-directory={folder}"])
            self.assertEqual(af.terminal_open_argv("ghostty", folder),
                             ["ghostty", f"--working-directory={folder}"])
            self.assertEqual(af.terminal_open_argv("alacritty", folder),
                             ["alacritty", f"--working-directory={folder}"])
            self.assertEqual(af.terminal_open_argv("kitty", folder),
                             ["kitty", f"--directory={folder}"])
            self.assertEqual(af.terminal_open_argv("konsole", folder),
                             ["konsole", "--workdir", folder])
            self.assertEqual(af.terminal_open_argv("wezterm", folder),
                             ["wezterm", "start", "--cwd", folder])
            self.assertEqual(af.terminal_open_argv("xterm", folder), ["xterm"])
            # Alternative Debian : binaire direct (ghostty) vs gnome-terminal.wrapper (options xterm : -e, sans
            # --working-directory= que le script Perl ignore).
            self.assertEqual(af.terminal_open_argv(alt_ghostty, folder),
                             [alt_ghostty, f"--working-directory={folder}"])
            self.assertEqual(af.terminal_open_argv(alt_gnometerm, folder), [alt_gnometerm])
            self.assertEqual(af.terminal_command(alt_gnometerm, ["sh", "-c", "true"]),
                             [alt_gnometerm, "-e", "sh", "-c", "true"])
            # Ne pas doubler l'option si l'utilisateur l'a déjà écrite dans les préférences.
            self.assertEqual(af.terminal_open_argv("kitty --directory=/autre", folder),
                             ["kitty", "--directory=/autre"])

    def test_gnome_terminal_wrapper_translates_dash_e(self):
        """Imite /usr/bin/gnome-terminal.wrapper d'Ubuntu 24.04 : traduit -e et jette les options inconnues."""
        import subprocess
        bin_dir = os.path.join(self.d, "bin")
        os.makedirs(bin_dir)
        out_file = os.path.join(self.d, "ran.txt")
        wrapper = os.path.join(bin_dir, "gnome-terminal.wrapper")
        with open(wrapper, "w", encoding="utf-8") as fh:
            fh.write(
                "#!/usr/bin/python3\n"
                "import subprocess, sys\n"
                "args = sys.argv[1:]\n"
                "cmd = []\n"
                "i = 0\n"
                "while i < len(args):\n"
                "    if args[i] in ('-e', '-x'):\n"
                "        cmd = args[i + 1:]\n"
                "        break\n"
                "    i += 1\n"
                "if cmd:\n"
                "    sys.exit(subprocess.call(cmd))\n"
                "sys.exit(0)\n"
            )
        os.chmod(wrapper, 0o755)
        alt = os.path.join(bin_dir, "x-terminal-emulator")
        os.symlink(wrapper, alt)

        with mock.patch.dict(os.environ, {"PATH": bin_dir + ":" + os.environ.get("PATH", "")}, clear=False):
            argv = af.terminal_command(alt, ["/bin/sh", "-c", f"printf ok > '{out_file}'"])
            subprocess.run(argv, check=True)
        with open(out_file, encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "ok")

    def test_launch_terminal_passes_workdir_flag_and_cwd(self):
        bin_dir = os.path.join(self.d, "bin")
        os.makedirs(bin_dir)
        _make_exec(bin_dir, "ghostty")

        class DummyPane:
            def current_dir(self):
                return "/tmp/projet"

        class DummyWin(af.FileActions):
            pane = DummyPane()

        win = DummyWin()
        calls = []
        with mock.patch.dict(os.environ, {"PATH": bin_dir, "TERMINAL": "ghostty"}, clear=False), \
                mock.patch.object(af, "_desktop_terminal", return_value=None), \
                mock.patch.object(af.subprocess, "Popen", side_effect=lambda *a, **kw: calls.append((a, kw))):
            win._launch_terminal("/tmp/projet")
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0][0], ["ghostty", "--working-directory=/tmp/projet"])
        self.assertEqual(calls[0][1]["cwd"], "/tmp/projet")
        self.assertTrue(calls[0][1]["start_new_session"])


if __name__ == "__main__":
    unittest.main()
