import contextlib
import filecmp
import itertools
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from odysseus.backend import archive, fileops, formats, fsinfo, tools  # noqa: E402
from odysseus.backend.engine import Job, PasswordRequired  # noqa: E402


def run(func):
    j = Job("test", func).run_sync()
    if j.state != "done":
        raise AssertionError(f"{j.state}: {j.error}\n{j.log}")
    return j.result


def no_trash(case):
    """Comme sur un support sans corbeille : ce qu'on remplace, les originaux dont on ne veut plus sont supprimés, et la
    vraie corbeille n'est pas remplie par les essais. Avec elle : question_cases (ExtractionTest, ToolTest)."""
    for name, new in (("_retire", lambda _place: False), ("throw", lambda _job, paths: list(paths))):
        patch = mock.patch.object(fileops, name, new)
        patch.start()
        case.addCleanup(patch.stop)


class BackendTest(unittest.TestCase):
    def setUp(self):
        no_trash(self)
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        self.src = os.path.join(self.root, "projet")
        os.makedirs(os.path.join(self.src, "sous dossier"))
        with open(os.path.join(self.src, "lisez-moi.txt"), "w") as f:
            f.write("Bonjour é à ü\n" * 100)
        with open(os.path.join(self.src, "sous dossier", "data.bin"), "wb") as f:
            f.write(os.urandom(50000))

    def tearDown(self):
        self.tmp.cleanup()

    def roundtrip(self, fmt, **kw):
        o = archive.CreateOptions(fmt=fmt, **kw)
        out = archive.default_output([self.src], fmt)
        run(lambda j: archive.create(j, [self.src], out, o))
        self.assertTrue(os.path.exists(out), out)
        listing = archive.list_archive(out, kw.get("password"))
        names = {e.path for e in listing.entries}
        self.assertIn("projet/sous dossier/data.bin", names)
        run(lambda j: archive.test(j, out, kw.get("password", "")))
        dest = os.path.join(self.root, "out-" + fmt)
        run(lambda j: archive.extract(j, out, archive.ExtractOptions(dest=dest, password=kw.get("password", ""))))
        with open(os.path.join(dest, "projet", "lisez-moi.txt")) as f:
            self.assertIn("Bonjour é", f.read())
        return out

    def test_formats(self):
        for fmt in ("7z", "zip", "tar", "tar.gz", "tar.bz2", "tar.xz", "tar.zst", "tar.br", "tar.lz4", "wim"):
            with self.subTest(fmt=fmt):
                self.roundtrip(fmt)

    def test_encrypted(self):
        out = self.roundtrip("7z", password="s3cret", encrypt_names=True)
        with self.assertRaises(PasswordRequired):
            archive.list_archive(out)
        self.assertTrue(archive.needs_password(out))
        j = Job("x", lambda j: archive.extract(j, out, archive.ExtractOptions(dest=self.root + "/bad", password="nope"))).run_sync()
        self.assertEqual(j.state, "failed")
        self.roundtrip("zip", password="s3cret")

    def test_stream_single(self):
        f = os.path.join(self.src, "lisez-moi.txt")
        for fmt in ("gz", "zst", "br", "lz4", "xz", "bz2"):
            with self.subTest(fmt=fmt):
                out = f"{f}.{fmt}"
                run(lambda j: archive.create(j, [f], out, archive.CreateOptions(fmt=fmt, level=3)))
                lst = archive.list_archive(out)
                self.assertEqual(len(lst.top_level()), 1)
                dest = os.path.join(self.root, "s-" + fmt)
                run(lambda j: archive.extract(j, out, archive.ExtractOptions(dest=dest)))
                self.assertTrue(os.path.exists(os.path.join(dest, "lisez-moi.txt")), os.listdir(dest))

    def test_modify(self):
        out = self.roundtrip("7z")
        extra = os.path.join(self.root, "ajout.txt")
        open(extra, "w").write("x")
        run(lambda j: archive.add_to_archive(j, out, [extra], inner_dir="projet/sous dossier"))
        self.assertIsNotNone(archive.list_archive(out).get("projet/sous dossier/ajout.txt"))
        run(lambda j: archive.rename_in_archive(j, out, "projet/lisez-moi.txt", "projet/README.txt"))
        run(lambda j: archive.delete_from_archive(j, out, ["projet/sous dossier"]))
        names = {e.path for e in archive.list_archive(out).entries}
        self.assertEqual(names, {"projet", "projet/README.txt"})

    def test_convert_and_volumes(self):
        out = self.roundtrip("zip")
        conv = os.path.join(self.root, "conv.tar.zst")
        run(lambda j: archive.convert(j, out, conv, archive.CreateOptions(fmt="tar.zst")))
        self.assertIsNotNone(archive.list_archive(conv).get("projet/lisez-moi.txt"))
        vol = os.path.join(self.root, "vol.7z")
        run(lambda j: archive.create(j, [self.src], vol, archive.CreateOptions(fmt="7z", level=0, volume_size="20k")))
        self.assertTrue(os.path.exists(vol + ".002"))
        run(lambda j: archive.extract(j, vol + ".001", archive.ExtractOptions(dest=self.root + "/v")))
        self.assertTrue(os.path.exists(self.root + "/v/projet/sous dossier/data.bin"))

    def test_existing_tar_archive_not_overwritten(self):
        """TAR.GZ & co. : une archive du même nom (une sauvegarde…) ne doit jamais être écrasée."""
        out = os.path.join(self.root, "projet.tar.gz")
        with open(out, "wb") as f:
            f.write(b"ANCIENNE SAUVEGARDE")
        made = run(lambda j: archive.create(j, [self.src], out, archive.CreateOptions(fmt="tar.gz")))
        self.assertEqual(open(out, "rb").read(), b"ANCIENNE SAUVEGARDE")
        self.assertEqual(os.path.basename(made), "projet (2).tar.gz")
        self.assertIn("projet/lisez-moi.txt", {e.path for e in archive.list_archive(made).entries})

    def test_existing_zip_and_7z_not_updated(self):
        """ZIP / 7Z : par défaut, une archive du même nom n'est pas modifiée (« a » de 7-Zip la mettait
        à jour en silence) : « projet (2).zip ». La mise à jour reste possible si on la demande."""
        for fmt in ("zip", "7z"):
            with self.subTest(fmt=fmt):
                out = os.path.join(self.root, "projet." + fmt)
                first = run(lambda j: archive.create(j, [self.src], out, archive.CreateOptions(fmt=fmt)))
                self.assertEqual(first, out)
                before = open(out, "rb").read()
                made = run(lambda j: archive.create(j, [self.src], out, archive.CreateOptions(fmt=fmt)))
                self.assertEqual(os.path.basename(made), f"projet (2).{fmt}")
                self.assertEqual(open(out, "rb").read(), before)
                same = run(lambda j: archive.create(j, [self.src], out,
                                                    archive.CreateOptions(fmt=fmt, update_mode="add")))
                self.assertEqual(same, out)

    def test_volumes_never_overwrite_previous_set(self):
        for fmt in ("tar.gz", "7z"):
            with self.subTest(fmt=fmt):
                out = os.path.join(self.root, "vol." + fmt)
                o = archive.CreateOptions(fmt=fmt, level=0, volume_size="20k")
                run(lambda j: archive.create(j, [self.src], out, o))
                first = {n: open(os.path.join(self.root, n), "rb").read()
                         for n in os.listdir(self.root) if n.startswith("vol." + fmt + ".")}
                self.assertIn(f"vol.{fmt}.001", first)
                made = run(lambda j: archive.create(j, [self.src], out, o))
                self.assertEqual(os.path.basename(made), f"vol (2).{fmt}")
                for n, data in first.items():
                    self.assertEqual(open(os.path.join(self.root, n), "rb").read(), data, n)

    def test_split_preserves_existing_outputs(self):
        from pathlib import Path

        for suffix in (".002", ".003", ".sha256"):
            with self.subTest(suffix=suffix), tempfile.TemporaryDirectory() as d:
                src = Path(d, "archive")
                src.write_bytes(b"abcdefgh")
                other = Path(d, "archive" + suffix)
                other.write_bytes(b"autre sauvegarde")
                job = Job("test", lambda j: tools.split_file(j, str(src), 4, remove_original=True,
                                                            write_hash=True)).run_sync()
                self.assertEqual(other.read_bytes() if other.exists() else None, b"autre sauvegarde")
                self.assertEqual(job.state, "failed")
                self.assertEqual(src.read_bytes(), b"abcdefgh")
                self.assertEqual(set(Path(d).iterdir()), {src, other})

    def test_split_late_conflict(self):
        from pathlib import Path

        src = Path(self.root, "archive")
        src.write_bytes(b"abcdefgh")
        other = Path(self.root, "archive.002")

        def progress(*args):
            if not other.exists():
                other.write_bytes(b"autre sauvegarde")

        def split(job):
            job.progress = progress
            return tools.split_file(job, str(src), 4, remove_original=True)

        job = Job("test", split).run_sync()
        self.assertEqual(other.read_bytes(), b"autre sauvegarde")
        self.assertEqual(job.state, "failed")
        self.assertEqual(src.read_bytes(), b"abcdefgh")

    def test_split_recheck_before_removing_original(self):
        from pathlib import Path
        from unittest.mock import patch

        for action in ("replace", "edit", "cancel", "success"):
            with self.subTest(action=action), tempfile.TemporaryDirectory() as d:
                src = Path(d, "archive")
                src.write_bytes(b"abcdefgh")
                job = Job("test", lambda j: tools.split_file(j, str(src), 4, remove_original=True))

                def flush(first):
                    if action == "replace":
                        other = Path(d, "nouvelle")
                        other.write_bytes(b"ABCDEFGH")
                        other.replace(src)
                    elif action == "edit":
                        src.write_bytes(b"modification")
                    elif action == "cancel":
                        job.cancel()

                with patch("odysseus.backend.fileops.flush_to_disk", flush):
                    job.run_sync()
                if action == "cancel":          # annulé : l'original seul, sans série à côté
                    self.assertEqual([p.name for p in Path(d).iterdir()], ["archive"])
                else:
                    self.assertEqual(Path(d, "archive.001").read_bytes(), b"abcd")
                    self.assertEqual(Path(d, "archive.002").read_bytes(), b"efgh")
                if action == "success":
                    self.assertEqual(job.state, "done")
                    self.assertFalse(src.exists())
                else:
                    self.assertTrue(src.exists())
                    expected = {"replace": b"ABCDEFGH", "edit": b"modification", "cancel": b"abcdefgh"}
                    self.assertEqual(src.read_bytes(), expected[action])
                    self.assertEqual(job.state, "cancelled" if action == "cancel" else "failed")

    def test_split_recheck_volumes_before_removing_original(self):
        from pathlib import Path
        from unittest.mock import patch

        for action in ("missing", "edit", "extra", "replace_open"):
            with self.subTest(action=action), tempfile.TemporaryDirectory() as d:
                src = Path(d, "archive")
                src.write_bytes(b"abcdefgh")
                first = Path(d, "archive.001")
                second = Path(d, "archive.002")
                extra = Path(d, "archive.003")
                job = Job("test", lambda j: tools.split_file(j, str(src), 4, remove_original=True))

                def progress(*args):
                    # Le premier volume est encore ouvert en écriture.
                    if action == "replace_open" and first.exists() and not second.exists():
                        other = Path(d, "autre")
                        other.write_bytes(b"1234")
                        other.replace(first)

                def flush(path):
                    if action == "missing":
                        second.unlink()
                    elif action == "edit":
                        first.write_bytes(b"modification")
                    elif action == "extra":
                        extra.write_bytes(b"autre")

                job.progress = progress
                with patch("odysseus.backend.fileops.flush_to_disk", flush):
                    job.run_sync()
                self.assertTrue(src.exists())
                self.assertEqual(src.read_bytes(), b"abcdefgh")
                self.assertEqual(job.state, "failed")
                if action == "replace_open":
                    self.assertEqual(first.read_bytes(), b"1234")
                elif action == "extra":
                    self.assertEqual(extra.read_bytes(), b"autre")

    def test_split_exact_and_empty(self):
        from pathlib import Path

        for data, volumes in ((b"abcdefgh", [b"abcd", b"efgh"]), (b"", [b""])):
            with self.subTest(data=data), tempfile.TemporaryDirectory() as d:
                src = Path(d, "archive")
                src.write_bytes(data)
                parts = run(lambda j: tools.split_file(j, str(src), 4, write_hash=True))
                self.assertEqual([Path(p).read_bytes() for p in parts], volumes)
                self.assertTrue(Path(d, "archive.sha256").is_file())
                self.assertFalse(Path(d, f"archive.{len(parts) + 1:03d}").exists())

    def test_part_file_left_alone(self):
        """« X.part » d'un téléchargement en cours ne sert jamais de fichier temporaire."""
        out = os.path.join(self.root, "projet.tar.gz")
        with open(out + ".part", "w") as f:
            f.write("téléchargement")
        run(lambda j: archive.create(j, [self.src], out, archive.CreateOptions(fmt="tar.gz")))
        self.assertEqual(open(out + ".part").read(), "téléchargement")

    def test_extract_skip_keeps_archive_to_delete(self):
        """« Ignorer » + « Supprimer l'archive » : rien n'est extrait, l'archive est la seule copie,
        elle reste."""
        arc = os.path.join(self.root, "projet.zip")
        run(lambda j: archive.create(j, [self.src], arc, archive.CreateOptions(fmt="zip")))
        for mode in ("smart", "never"):
            with self.subTest(mode=mode):
                j = Job("x", lambda j: archive.extract(j, arc, archive.ExtractOptions(
                    subfolder=mode, overwrite="skip", delete_after=True))).run_sync()
                self.assertEqual(j.state, "done", j.error)
                self.assertTrue(os.path.exists(arc), "archive supprimée alors que rien n'a été extrait")
                self.assertTrue(getattr(j, "archive_kept", False))
        out = os.path.join(self.root, "ailleurs")
        run(lambda j: archive.extract(j, arc, archive.ExtractOptions(dest=out, delete_after=True)))
        self.assertFalse(os.path.exists(arc), "tout extrait : l'archive est supprimée comme demandé")

    def test_extract_delete_rechecks_archive(self):
        from pathlib import Path
        from unittest.mock import patch

        for action in ("edit", "cancel", "replace_second", "missing_second"):
            with self.subTest(action=action), tempfile.TemporaryDirectory() as d:
                multi = action.endswith("_second")
                base = Path(d, "test.7z" if multi else "test.zip")
                options = archive.CreateOptions(fmt="7z" if multi else "zip", level=0,
                                                volume_size="20k" if multi else "")
                run(lambda j: archive.create(j, [self.src], str(base), options))
                first = Path(str(base) + ".001") if multi else base
                second = Path(str(base) + ".002")
                before = first.read_bytes()
                dest = Path(d, "sortie")
                opts = archive.ExtractOptions(dest=str(dest), subfolder="never", delete_after=True)
                job = Job("test", lambda j: archive.extract(j, str(first), opts))

                def flush(path):
                    if action == "edit":
                        with first.open("ab") as fh:
                            fh.write(b"nouveau")
                    elif action == "cancel":
                        job.cancel()
                    elif action == "replace_second":
                        other = Path(d, "autre")
                        other.write_bytes(b"autre")
                        other.replace(second)
                    else:
                        second.unlink()

                with patch("odysseus.backend.fileops.flush_to_disk", flush):
                    job.run_sync()
                self.assertTrue((dest / "projet" / "lisez-moi.txt").is_file(), job.error)
                self.assertTrue(first.exists(), "premier volume supprimé")
                self.assertEqual(first.read_bytes(), before + (b"nouveau" if action == "edit" else b""))
                if action == "replace_second":
                    self.assertEqual(second.read_bytes(), b"autre")
                self.assertEqual(job.state, "cancelled" if action == "cancel" else "failed")

    def test_smart_folder_permissions(self):
        """Extraction intelligente à plusieurs éléments : dossier en droits ordinaires (pas 0700)."""
        from odysseus.backend.engine import UMASK
        arc = os.path.join(self.root, "deux.zip")
        run(lambda j: archive.create(j, [os.path.join(self.src, "lisez-moi.txt"),
                                         os.path.join(self.src, "sous dossier")], arc,
                                     archive.CreateOptions(fmt="zip")))
        out = os.path.join(self.root, "sortie")
        os.makedirs(out)
        dest = run(lambda j: archive.extract(j, arc, archive.ExtractOptions(dest=out, subfolder="smart")))
        self.assertEqual(stat.S_IMODE(os.stat(dest).st_mode), 0o777 & ~UMASK)

    def test_unreadable_file_reported(self):
        """Un fichier illisible est sauté : l'archive est gardée et le fichier signalé, en 7z comme en
        tar.gz (avant : succès silencieux en 7z / zip, échec complet en tar.gz)."""
        import subprocess as sp
        if not shutil.which("setpriv") or os.getuid() != 0:
            self.skipTest("setpriv / root requis pour rendre un fichier illisible")
        code = ("import sys; sys.path.insert(0, %r)\n"
                "from odysseus.backend import archive\nfrom odysseus.backend.engine import Job\n"
                "j = Job('x', lambda j: None)\n"
                "out = archive.create(j, [%r], %r, archive.CreateOptions(fmt=%r))\n"
                "print([p.rsplit('/', 1)[-1] for p, _ in j.skipped_files])")
        secret = os.path.join(self.src, "secret.txt")
        with open(secret, "w") as f:
            f.write("x")
        os.chmod(secret, 0)
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        # tar traduit ses messages : sur un système en français, « Cannot open » n'était pas reconnu et UN fichier
        # illisible faisait échouer toute l'archive (sans paquet de langue installé, la 3e passe est sans effet)
        for fmt, lang in (("7z", "C.UTF-8"), ("tar.gz", "C.UTF-8"), ("tar.gz", "fr_FR.UTF-8")):
            out = os.path.join(self.root, f"illisible-{lang}.{fmt}")
            r = sp.run(["setpriv", "--bounding-set", "-dac_override,-dac_read_search,-fowner", sys.executable,
                        "-c", code % (root, self.src, out, fmt)], capture_output=True, text=True,
                       env={**os.environ, "LC_ALL": lang, "LANG": lang, "LANGUAGE": lang[:2]})
            self.assertEqual(r.returncode, 0, r.stderr[-500:])
            self.assertEqual(r.stdout.strip(), "['secret.txt']", (fmt, lang))
            self.assertTrue(os.path.exists(out), fmt)

    def test_checksum_file_from_windows(self):
        """Marque BOM en tête (HashCheck, Bloc-notes, PowerShell) : la PREMIÈRE ligne était ignorée sans rien dire,
        « tous intacts » même si ce fichier-là était abîmé. Nom non UTF-8 (sha256sum) : « Absent »."""
        import hashlib
        d = os.path.join(self.root, "empreintes")
        os.makedirs(d)
        with open(os.path.join(d, "un.iso"), "wb") as f:
            f.write(b"abime")
        with open(os.path.join(d, "deux.iso"), "wb") as f:
            f.write(b"bon")
        text = f"{hashlib.sha256(b'intact').hexdigest()} *un.iso\r\n{hashlib.sha256(b'bon').hexdigest()} *deux.iso\r\n"
        for encoding in ("utf-8", "utf-8-sig", "utf-16"):
            path = os.path.join(d, f"{encoding}.sha256")
            with open(path, "w", encoding=encoding, newline="") as f:
                f.write(text)
            res = run(lambda j: tools.verify_hash_file(j, path))
            self.assertEqual([(os.path.basename(r["path"]), r["status"]) for r in res],
                             [("un.iso", "mismatch"), ("deux.iso", "ok")], encoding)
        os.makedirs(os.path.join(d, "Photos"))
        shutil.copy(os.path.join(d, "deux.iso"), os.path.join(d, "Photos", "a.jpg"))
        path = os.path.join(d, "sous-dossier.sha256")
        with open(path, "w", newline="") as f:
            f.write(f"{hashlib.sha256(b'bon').hexdigest()} *Photos\\a.jpg\r\n")
        self.assertEqual([r["status"] for r in run(lambda j: tools.verify_hash_file(j, path))], ["ok"])
        with open(os.path.join(d.encode(), b"caf\xe9.txt"), "wb") as f:
            f.write(b"bon")
        path = os.path.join(d, "latin.sha256")
        with open(path, "wb") as f:
            f.write(hashlib.sha256(b"bon").hexdigest().encode() + b"  caf\xe9.txt\n")
        self.assertEqual([r["status"] for r in run(lambda j: tools.verify_hash_file(j, path))], ["ok"])

    def _seven(self, *args):
        import subprocess as sp
        return sp.run(["7z", *args], stdin=sp.DEVNULL, capture_output=True, text=True, timeout=30).stdout

    def test_edit_through_link_and_keep_mode(self):
        """Archive ouverte par un lien : 7-Zip remplaçait le LIEN par une copie, la vraie archive restait telle
        quelle. Et une archive privée (0600) devenait lisible par tous à la première modification."""
        real_dir, link_dir = os.path.join(self.root, "vrai"), os.path.join(self.root, "liens")
        os.makedirs(real_dir)
        os.makedirs(link_dir)
        a, b = os.path.join(self.root, "a.txt"), os.path.join(self.root, "b.txt")
        for f in (a, b):
            with open(f, "w") as fh:
                fh.write(f)
        for ext, real_name in (("7z", "x.7z"), ("zip", "x.zip"), ("tar", "x.tar"), ("zip", "sauvegarde")):
            real, link = os.path.join(real_dir, real_name), os.path.join(link_dir, "lien." + ext)
            self._seven("a", "-t" + ext, real + "." + ext, a)
            os.rename(real + "." + ext, real)
            os.chmod(real, 0o600)
            os.symlink(real, link)
            run(lambda j: archive.add_to_archive(j, link, [b]))
            run(lambda j: archive.add_to_archive(j, link, [b], "sous"))
            run(lambda j: archive.new_folder_in_archive(j, link, "neuf"))
            run(lambda j: archive.rename_in_archive(j, link, "a.txt", "z.txt"))
            run(lambda j: archive.delete_from_archive(j, link, ["b.txt"]))
            self.assertTrue(os.path.islink(link), real_name)
            self.assertEqual(sorted(e.path for e in archive.list_archive(link).entries if not e.is_dir),
                             ["sous/b.txt", "z.txt"], real_name)
            self.assertEqual(stat.S_IMODE(os.stat(real).st_mode), 0o600, real_name)
            self.assertEqual(os.listdir(link_dir), [os.path.basename(link)])
            self.assertEqual(os.listdir(real_dir), [real_name])
            run(lambda j: archive.create(j, [a], link, archive.CreateOptions(fmt=ext, update_mode="add")))
            self.assertTrue(os.path.islink(link), real_name)
            self.assertIn("a.txt", [e.path for e in archive.list_archive(link).entries])
            self.assertEqual(stat.S_IMODE(os.stat(real).st_mode), 0o600, real_name)
            os.remove(link)
            os.remove(real)

    def test_edit_swaps_at_the_end(self):
        """7-Zip supprimait l'ancienne archive, puis renommait la nouvelle : courant coupé entre les deux, plus rien sous
        ce nom ; et la version enregistrée entre-temps par un autre programme disparaissait."""
        folder, d, b = (os.path.join(self.root, n) for n in ("lots", "d", "b.txt"))
        old = os.path.join(self.root, "avant", "d")
        for f in (folder + "/lot", b, d + "/a", d + "/b", old + "/a", old + "/c"):
            os.makedirs(os.path.dirname(f), exist_ok=True)
            with open(f, "w") as fh:
                fh.write(f)
        os.remove(folder + "/lot")
        os.utime(old + "/a", (1700000000, 1700000000))

        def update(mode):
            return lambda j, x: archive.create(j, [d], x, archive.CreateOptions(fmt=x.rsplit(".", 1)[1],
                                                                                update_mode=mode))
        changes = [(lambda j, x: archive.add_to_archive(j, x, [b]), "b.txt d/a d/c"),
                   (lambda j, x: archive.add_to_archive(j, x, [b], "sous"), "d/a d/c sous/b.txt"),
                   (lambda j, x: archive.rename_in_archive(j, x, "d/a", "d/z"), "d/c d/z"),
                   (lambda j, x: archive.delete_from_archive(j, x, ["d/a"]), "d/c"),
                   (lambda j, x: archive.new_folder_in_archive(j, x, "neuf"), "d/a d/c"),
                   (update("add"), "d/a d/b d/c"), (update("update"), "d/a d/b d/c"),
                   (update("sync"), "d/a d/b"), (update("fresh"), "d/a d/c")]

        def read(path):
            with open(path, "rb") as fh:
                return fh.read()
        other, tool = b"enregistree par un autre programme", Job.run_tool

        def saved_meanwhile(job, *args, **kw):
            out = tool(job, *args, **kw)
            with open(lot, "wb") as fh:
                fh.write(other)
            return out
        for ext in ("zip", "7z", "tar"):
            for i, (change, names) in enumerate(changes):
                with self.subTest(ext=ext, change=i):
                    lot = os.path.join(folder, "lot." + ext)
                    self._seven("a", lot, old)
                    before = read(lot)
                    with mock.patch.object(fileops, "swap_in", side_effect=OSError(5, "coupure")):
                        self.assertEqual(Job("", lambda j: change(j, lot)).run_sync().error, "coupure")
                    self.assertEqual((read(lot) == before, os.listdir(folder)), (True, ["lot." + ext]))
                    run(lambda j: change(j, lot))
                    entries = archive.list_archive(lot).entries
                    self.assertEqual(" ".join(sorted(e.path for e in entries if not e.is_dir)), names)
                    self.assertEqual("neuf" in [e.path for e in entries], i == 4)
                    with mock.patch.object(Job, "run_tool", saved_meanwhile):
                        self.assertEqual(Job("", lambda j: change(j, lot)).run_sync().state, "failed")
                    self.assertEqual((read(lot), os.listdir(folder)), (other, ["lot." + ext]))
                    os.remove(lot)

    def test_add_to_protected_archive(self):
        """Sans mot de passe, le fichier ajouté à une archive protégée y était rangé EN CLAIR, sans rien dire ;
        avec un mot de passe mal tapé, il n'était lisible qu'avec la faute de frappe."""
        a, b = os.path.join(self.root, "a.txt"), os.path.join(self.root, "b.txt")
        for f in (a, b):
            with open(f, "w") as fh:
                fh.write(f)
        for ext in ("7z", "zip"):
            arc = os.path.join(self.root, "coffre." + ext)
            self._seven("a", "-pmdp", arc, a)
            with open(arc, "rb") as fh:
                before = fh.read()
            for bad in ("", "faux"):
                job = Job("t", lambda j: archive.add_to_archive(j, arc, [b], "", bad)).run_sync()
                self.assertEqual((job.state, job.needs_password), ("failed", True), (ext, bad))
                with open(arc, "rb") as fh:
                    self.assertEqual(fh.read(), before)
            run(lambda j: archive.add_to_archive(j, arc, [b], "", "mdp"))
            self.assertEqual([(e.path, e.encrypted) for e in archive.list_archive(arc, "mdp").entries],
                             [("a.txt", True), ("b.txt", True)])

    def test_tar_names_starting_with_dash(self):
        """« -v » était pris pour une OPTION de tar : absent de l'archive et pourtant supprimé ensuite ;
        « --checkpoint-action=exec=… » exécutait la commande écrite dans le nom du fichier."""
        import subprocess as sp
        d = os.path.join(self.root, "tirets")
        os.makedirs(os.path.join(d, "-dossier"))
        names = ["-v", "--checkpoint=1", "--checkpoint-action=exec=cd ..;touch PIRATE", "-notes.txt", "normal.txt"]
        for n in names + ["-dossier/dedans.txt"]:
            with open(os.path.join(d, n), "w") as f:
                f.write(n)
        cwd = os.getcwd()
        os.chdir(os.path.join(self.root, "tirets"))
        try:
            out = run(lambda j: archive.create(j, [os.path.join(d, n) for n in names + ["-dossier"]],
                                               os.path.join(self.root, "tirets.tar.gz"),
                                               archive.CreateOptions(fmt="tar.gz", delete_after=True)))
        finally:
            os.chdir(cwd)
        self.assertFalse(os.path.exists(os.path.join(self.root, "PIRATE")), "commande exécutée")
        listed = sp.run(["tar", "-tzf", out], capture_output=True, text=True).stdout.split("\n")
        self.assertEqual(sorted(filter(None, listed)), sorted(names + ["-dossier/", "-dossier/dedans.txt"]))
        self.assertEqual(os.listdir(d), [])

    def test_tar_many_warnings_does_not_block(self):
        """Plus de 64 Ko d'avertissements : tar attendait qu'on les lise, nous attendions tar, pour toujours."""
        import socket
        import threading
        d = os.path.join(self.root, "prises")
        os.makedirs(d)
        with open(os.path.join(d, "ok.txt"), "w") as f:
            f.write("ok")
        cwd = os.getcwd()
        os.chdir(d)                       # le chemin d'une prise est limité à 108 octets
        try:
            for i in range(1500):
                with socket.socket(socket.AF_UNIX) as k:
                    k.bind(f"prise-au-nom-assez-long-{i:05d}")
        finally:
            os.chdir(cwd)
        job = Job("x", lambda j: archive.create(j, [d], os.path.join(self.root, "prises.tar.gz"),
                                                archive.CreateOptions(fmt="tar.gz")))
        t = threading.Thread(target=job.run_sync, daemon=True)
        t.start()
        t.join(20)
        blocked = t.is_alive()
        if blocked:
            job.cancel()
            t.join(5)
        self.assertFalse(blocked, "compression bloquée")
        self.assertEqual(job.state, "done", job.error)

    def test_delete_after_keeps_unreadable_files(self):
        """« Supprimer les originaux après compression » : un fichier, un dossier illisibles manquent à l'archive, rien
        ne part, et c'est dit (en tar.*, supprimés avec les autres ; en 7z et zip, le dossier manquait sans un mot)."""
        import subprocess as sp
        if not shutil.which("setpriv") or os.getuid() != 0:
            self.skipTest("setpriv / root requis pour rendre un fichier illisible")
        code = ("import sys; sys.path.insert(0, %r)\n"
                "from odysseus.backend import archive\nfrom odysseus.backend.engine import Job\n"
                "j = Job('x', lambda j: None)\n"
                "archive.create(j, [%r], %r, archive.CreateOptions(fmt=%r, delete_after=True))\n"
                "print(j.sources_kept, len(j.skipped_files))\n")
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        for fmt in ("tar.gz", "zip", "7z"):
            with self.subTest(fmt=fmt):
                src = os.path.join(self.root, "a-" + fmt.replace(".", ""))
                os.makedirs(os.path.join(src, "sous"))
                for n in ("lu.txt", "sous/lu2.txt", "sous/secret.txt"):
                    with open(os.path.join(src, n), "w") as f:
                        f.write("x")
                os.chmod(os.path.join(src, "sous", "secret.txt"), 0)
                os.mkdir(os.path.join(src, "fermé"), 0)
                out = src + "." + fmt
                r = sp.run(["setpriv", "--bounding-set", "-dac_override,-dac_read_search,-fowner", sys.executable,
                            "-c", code % (root, src, out, fmt)], capture_output=True, text=True)
                self.assertEqual((r.returncode, r.stdout.split()), (0, ["True", "2"]), r.stderr[-500:])
                self.assertTrue(os.path.exists(out))
                self.assertEqual((sorted(os.listdir(src)), sorted(os.listdir(os.path.join(src, "sous")))),
                                 (["fermé", "lu.txt", "sous"], ["lu2.txt", "secret.txt"]))

    def test_extract_into_existing_folder_and_selected_items(self):
        """« Extraire dans un dossier » : un dossier neuf, jamais celui du même nom qui existe ; éléments
        choisis : posés sans leur chemin dans l'archive (pas dans le dossier source à côté)."""
        arc = os.path.join(self.root, "projet.zip")
        run(lambda j: archive.create(j, [self.src], arc, archive.CreateOptions(fmt="zip")))
        with open(os.path.join(self.src, "lisez-moi.txt"), "w") as f:
            f.write("MODIFIÉ DEPUIS")
        for over in ("rename", "overwrite"):
            dest = run(lambda j: archive.extract(j, arc, archive.ExtractOptions(subfolder="always", overwrite=over)))
            self.assertNotEqual(dest, self.src)
        self.assertEqual(open(os.path.join(self.src, "lisez-moi.txt")).read(), "MODIFIÉ DEPUIS")
        before = sorted(os.listdir(self.src))
        out = os.path.join(self.root, "choix")
        os.makedirs(out)
        run(lambda j: archive.extract(j, arc, archive.ExtractOptions(dest=out, subfolder="never",
                                                                      files=["projet/lisez-moi.txt"])))
        self.assertEqual(os.listdir(out), ["lisez-moi.txt"])
        self.assertEqual(sorted(os.listdir(self.src)), before)
        tmp = run(lambda j: archive.extract_to_temp(j, arc, ["projet/sous dossier"]))
        self.assertEqual(os.listdir(tmp), ["sous dossier"])

    def test_smart_destination(self):
        out = self.roundtrip("7z")
        o = archive.ExtractOptions(dest=self.root, subfolder="smart")
        self.assertEqual(archive.resolve_destination(out, o), self.root)

    def test_tools(self):
        res = run(lambda j: tools.hash_files(j, [self.src], ["CRC32", "SHA-256", "CRC64"]))
        self.assertEqual(len(res), 2)
        hf = os.path.join(self.root, "projet.sha256")
        open(hf, "w").write(tools.format_hash_file(res, "SHA-256", self.root))
        checked = run(lambda j: tools.verify_hash_file(j, hf))
        self.assertTrue(all(c["status"] == "ok" for c in checked), checked)
        self.assertEqual(tools.hash_text("123456789", "CRC64"), "995dc9bbdf1939fa")
        big = os.path.join(self.src, "sous dossier", "data.bin")
        parts = run(lambda j: tools.split_file(j, big, 7000))
        self.assertEqual(len(parts), 8)
        os.rename(big, big + ".orig")
        joined = run(lambda j: tools.join_files(j, parts[0]))
        self.assertEqual(open(joined, "rb").read(), open(big + ".orig", "rb").read())
        dups = run(lambda j: tools.find_duplicates(j, [self.src]))
        self.assertEqual(len(dups), 1)
        cmp = run(lambda j: tools.compare_files(j, joined, big + ".orig"))
        self.assertTrue(cmp.identical)
        victim = os.path.join(self.root, "victim")
        os.makedirs(victim + "/a")
        open(victim + "/a/x", "w").write("secret")
        run(lambda j: tools.secure_delete(j, [victim], passes=2))
        self.assertFalse(os.path.exists(victim))
        pw = tools.generate_password(20)
        self.assertEqual(len(pw), 20)
        self.assertEqual(tools.parse_size("4,7g"), int(4.7 * 1024 ** 3))

    def test_secure_delete_keeps_link_target(self):
        """Un lien symbolique choisi directement est supprimé seul : la cible garde contenu et droits."""
        target = os.path.join(self.root, "cible", "precieux.txt")
        os.makedirs(os.path.dirname(target))
        with open(target, "w") as fh:
            fh.write("contenu précieux é à ü\n" * 50)
        os.chmod(target, 0o640)
        with open(target, "rb") as fh:
            before = fh.read()
        link_dir = os.path.join(self.root, "liens")
        os.makedirs(link_dir)
        link = os.path.join(link_dir, "lien")
        os.symlink(target, link)
        run(lambda j: tools.secure_delete(j, [link], passes=2))
        self.assertFalse(os.path.lexists(link))
        with open(target, "rb") as fh:
            self.assertEqual(fh.read(), before)
        self.assertEqual(os.stat(target).st_mode & 0o777, 0o640)
        self.assertEqual(os.listdir(os.path.dirname(target)), ["precieux.txt"])  # rien d'autre créé
        self.assertEqual(os.listdir(link_dir), [])

    def test_secure_delete_folder_and_its_content(self):
        """Un dossier et son contenu choisis ensemble (résultats de recherche), y compris par un lien que ce dossier
        contient : chacun effacé une fois. Avant, l'arrêt sur le second passage laissait le reste intact, en erreur."""
        for order in (1, -1):
            with self.subTest(order=order):
                paths = []
                for name in ("Dossier/a", "Dossier/b", "Privé/secret", "z"):
                    paths.append(os.path.join(self.root, "lot", name))
                    os.makedirs(os.path.dirname(paths[-1]), exist_ok=True)
                    with open(paths[-1], "w") as fh:
                        fh.write("secret")
                lot = os.path.join(self.root, "lot")
                os.symlink("../Privé", f"{lot}/Dossier/Alias")
                chosen = [f"{lot}/Dossier", f"{lot}/Dossier/a", f"{lot}/Dossier/Alias/secret", f"{lot}/z"]
                run(lambda j: tools.secure_delete(j, chosen[::order], passes=1))
                self.assertEqual((os.listdir(lot), os.listdir(f"{lot}/Privé")), (["Privé"], []))
                os.rmdir(f"{lot}/Privé"), os.rmdir(lot)

    def test_secure_delete_keeps_target_of_link_swapped_in(self):
        """Un fichier remplacé par un lien après le listage n'est pas suivi : la cible n'est pas écrasée."""
        target = os.path.join(self.root, "precieux.txt")
        with open(target, "w") as fh:
            fh.write("contenu précieux é à ü\n" * 50)
        with open(target, "rb") as fh:
            before = fh.read()
        victim = os.path.join(self.root, "victime.txt")
        with open(victim, "w") as fh:
            fh.write("à effacer\n")
        real_iter = tools.iter_files

        def swap_after_listing(paths, **how):
            out = real_iter(paths, **how)  # le fichier est encore un vrai fichier ici…
            os.remove(victim)
            os.symlink(target, victim)  # … puis un lien vers la cible prend sa place
            return out

        with mock.patch.object(tools, "iter_files", swap_after_listing):
            run(lambda j: tools.secure_delete(j, [victim], passes=2))
        self.assertFalse(os.path.lexists(victim))
        with open(target, "rb") as fh:
            self.assertEqual(fh.read(), before)
        self.assertEqual(sorted(os.listdir(self.root)), ["precieux.txt", "projet"])

    def test_mounted_disks(self):
        from odysseus.backend import devices
        fake = os.path.join(self.root, "mounts")
        with open(fake, "w") as fh:
            fh.write("""/dev/sda2 / ext4 rw 0 0
/dev/sda1 /boot/efi vfat rw 0 0
/dev/sda3 /home ext4 rw 0 0
/dev/sdb1 /mnt/Donn\\040es ext4 rw 0 0
/dev/sdb1 /srv/bind ext4 rw 0 0
/dev/sdc1 /run/media/tof/CLE_USB vfat rw 0 0
/dev/loop3 /snap/core/1 squashfs ro 0 0
tmpfs /tmp tmpfs rw 0 0
/dev/nvme0n1p4 /data btrfs rw 0 0
""")
        disks = devices.mounted_disks(fake, home="/home/tof")
        self.assertEqual([d.path for d in disks], ["/mnt/Donn es", "/run/media/tof/CLE_USB", "/data"])
        self.assertEqual(disks[0].name, "Donn es")
        fstab = os.path.join(self.root, "fstab")
        with open(fstab, "w") as fh:
            fh.write("# commentaire\nUUID=abcd / ext4 defaults 0 1\n/dev/sdb1 /mnt/Donn\\040es ext4 defaults 0 2\n"
                     "LABEL=Data /data btrfs defaults 0 0\n")
        points, devs = devices.fstab_entries(fstab)
        self.assertEqual(points, {"/", "/mnt/Donn es", "/data"})
        self.assertIn(os.path.realpath("/dev/sdb1"), devs)

    def test_detect(self):
        self.assertEqual(formats.split_archive_name("a.b.tar.gz"), ("a.b", "tar.gz"))
        self.assertEqual(formats.detect("x.tgz").kind, "tar-stream")
        self.assertEqual(formats.detect("x.7z.001").kind, "7z")
        self.assertEqual(formats.detect("x.txt").kind, "none")


if __name__ == "__main__":
    unittest.main()


class SmartExtractTest(unittest.TestCase):
    """« Extraire ici » (dossier intelligent) : une seule passe, rangement, noms déjà pris."""

    def setUp(self):
        import shutil
        import subprocess
        self.d = tempfile.mkdtemp()
        if not shutil.which("bzip2") or not shutil.which("tar"):
            self.skipTest("bzip2 / tar absents")
        with open(os.path.join(self.d, "solo.txt"), "w") as fh:
            fh.write("contenu\n")
        subprocess.run(["bzip2", "-k", os.path.join(self.d, "solo.txt")], check=True)
        os.makedirs(os.path.join(self.d, "racine"))
        with open(os.path.join(self.d, "racine", "a.txt"), "w") as fh:
            fh.write("a\n")
        subprocess.run(["tar", "-cjf", os.path.join(self.d, "un.tar.bz2"), "-C", self.d, "racine"], check=True)

    def _extract(self, name):
        o = archive.ExtractOptions(subfolder="smart", overwrite="rename")
        j = Job("x", lambda j: archive.extract(j, os.path.join(self.d, name), o)).run_sync()
        self.assertEqual(j.state, "done", j.error)
        return j.result

    def test_single_file_next_to_existing(self):
        self._extract("solo.txt.bz2")      # solo.txt existe déjà : pas de dossier « solo.txt »
        self.assertTrue(os.path.isfile(os.path.join(self.d, "solo (2).txt")))

    def test_tar_single_root_twice(self):
        self.assertEqual(self._extract("un.tar.bz2"), os.path.join(self.d, "racine (2)"))
        self.assertEqual(self._extract("un.tar.bz2"), os.path.join(self.d, "racine (3)"))
        self.assertFalse([n for n in os.listdir(self.d) if n.startswith(".odysseus-extract")])


class GioOpsTest(unittest.TestCase):
    """Opérations par GIO (emplacements sans chemin local), vérifiées ici sur des fichiers locaux."""

    def test_copy_rename_delete(self):
        from odysseus.backend import gioops
        d = tempfile.mkdtemp()
        os.makedirs(os.path.join(d, "src", "sous"))
        with open(os.path.join(d, "src", "sous", "f.txt"), "w") as fh:
            fh.write("x")
        os.makedirs(os.path.join(d, "dst"))
        res = Job("c", lambda j: gioops.transfer(j, [os.path.join(d, "src")], os.path.join(d, "dst"))).run_sync().result
        self.assertFalse(res.errors)
        self.assertTrue(os.path.isfile(os.path.join(d, "dst", "src", "sous", "f.txt")))
        gioops.transfer(Job("c", lambda j: None), [os.path.join(d, "src")], os.path.join(d, "dst"))
        self.assertEqual(len(os.listdir(os.path.join(d, "dst"))), 2)        # « src (copie) »
        new = gioops.rename(os.path.join(d, "dst", "src"), "renomme")
        self.assertTrue(new.endswith("renomme"))
        gioops.make_folder(os.path.join(d, "dst"), "vide")
        gioops.delete(Job("d", lambda j: None), [new, os.path.join(d, "dst", "vide")])
        self.assertEqual(len(os.listdir(os.path.join(d, "dst"))), 1)


class CreateSafetyTest(unittest.TestCase):
    """« Supprimer après » : jamais un original que l'archive ne rendrait pas ; annulation sans restes."""

    def setUp(self):
        no_trash(self)
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d)

    def write(self, rel, text, when=0.0):
        path = os.path.join(self.d, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(text)
        if when:
            os.utime(path, (when, when))
        return path

    def create(self, sources, out, **o):
        return Job("t", lambda j: archive.create(j, sources, os.path.join(self.d, out),
                                                 archive.CreateOptions(**o))).run_sync()

    def test_extract_same_name_twice(self):
        """Sans arborescence, « a/n.txt » et « b/n.txt » : un seul restait, puis « supprimer l'archive » effaçait l'autre."""
        both = [self.write("s/a/n.txt", "un"), self.write("s/b/n.txt", "deux")]
        self.assertTrue(both)
        for mode in ("overwrite", "skip", "rename", "ask"):
            for more in ({"keep_paths": False}, {"files": ["s/a/n.txt", "s/b/n.txt"]}):
                arc = os.path.join(self.d, "x.7z")
                self.assertEqual(self.create([os.path.join(self.d, "s")], "x.7z", fmt="7z").state, "done")
                out = os.path.join(self.d, "out")
                o = archive.ExtractOptions(dest=out, subfolder="never", overwrite=mode, delete_after=True, **more)
                job = Job("t", lambda j: archive.extract(j, arc, o)).run_sync()
                self.assertEqual(job.state, "done", job.error)
                got = sorted(open(os.path.join(out, n)).read() for n in os.listdir(out))
                self.assertEqual(got, ["deux", "un"], (mode, more))
                self.assertFalse(os.path.exists(arc))
                shutil.rmtree(out)

    def test_extract_tar_last_version(self):
        """tar complété par « tar -r » : la dernière version vaut ; avec « Ignorer », l'ancienne sortait."""
        f = self.write("f.txt", "vieux")
        arc = os.path.join(self.d, "x.tar")
        subprocess.run(["tar", "-cf", arc, "-C", self.d, "f.txt"], check=True)
        self.write("f.txt", "neuf")
        subprocess.run(["tar", "-rf", arc, "-C", self.d, "f.txt"], check=True)
        os.remove(f)
        for mode in ("skip", "overwrite"):
            out = os.path.join(self.d, "out-" + mode)
            o = archive.ExtractOptions(dest=out, subfolder="never", overwrite=mode)
            Job("t", lambda j: archive.extract(j, arc, o)).run_sync()
            with open(os.path.join(out, "f.txt")) as fh:
                self.assertEqual(fh.read(), "neuf", mode)

    def test_same_name_from_two_folders(self):
        """Résultats de recherche : deux « notes.txt » dans un tar.gz, un seul revenait à l'extraction."""
        both = [self.write("a/notes.txt", "un"), self.write("b/notes.txt", "deux")]
        for fmt in ("tar.gz", "7z", "zip"):
            job = self.create(both, "x." + fmt, fmt=fmt, delete_after=True)
            self.assertEqual(job.state, "failed", fmt)
            self.assertIn("notes.txt", job.error)
            self.assertEqual(sorted(os.listdir(self.d)), ["a", "b"])
            self.assertTrue(all(map(os.path.isfile, both)))

    def test_update_keeps_older_sources(self):
        """« Mettre à jour » garde la version la plus récente : une source plus ancienne n'est pas dans l'archive."""
        for fmt in ("7z", "zip"):
            for mode in ("update", "sync"):
                src = self.write("n.txt", "nouveau", 1.7e9)
                self.create([src], "x." + fmt, fmt=fmt)
                self.write("n.txt", "ancien, mais unique", 1.6e9)
                job = self.create([src], "x." + fmt, fmt=fmt, update_mode=mode, delete_after=True)
                self.assertEqual(job.state, "done", job.error)
                with open(src) as f:
                    self.assertEqual(f.read(), "ancien, mais unique", (fmt, mode))
                self.assertTrue(job.sources_kept_reason)
                os.remove(os.path.join(self.d, "x." + fmt))

    def test_custom_volume_size(self):
        """« 1,5g » est l'exemple donné dans la fenêtre : 7-Zip refuse une décimale ou un « Mo »."""
        src = os.path.join(self.d, "gros")
        with open(src, "wb") as f:
            f.write(os.urandom(700_000))
        for fmt in ("7z", "zip", "tar.gz"):
            for size, first in (("0,3m", 314572), ("250 Ko", 256000), ("0.25 Mio", 262144)):
                job = self.create([src], "v." + fmt, fmt=fmt, volume_size=size)
                self.assertEqual(job.state, "done", (fmt, size, job.error))
                self.assertEqual(os.path.getsize(os.path.join(self.d, f"v.{fmt}.001")), first)
                for n in os.listdir(self.d):
                    if n != "gros":
                        os.remove(os.path.join(self.d, n))

    def test_cancelled_split_leaves_nothing(self):
        src = os.path.join(self.d, "gros")
        with open(src, "wb") as f:
            f.write(os.urandom(3_000_000))

        def work(j):
            real = j.progress

            def progress(frac, text=""):
                real(frac, text)
                if os.path.exists(os.path.join(self.d, "x.tar.gz.002")):
                    j.cancel()
            j.progress = progress
            return archive.create(j, [src], os.path.join(self.d, "x.tar.gz"),
                                  archive.CreateOptions(fmt="tar.gz", volume_size="1000k", delete_after=True))
        job = Job("t", work).run_sync()
        self.assertEqual(job.state, "cancelled")
        self.assertEqual(os.listdir(self.d), ["gros"])


class AuditArchiveTest(unittest.TestCase):
    """Trouvailles de l'audit (novembre 2026) : « supprimer après » ne supprime que ce qui est sûr
    d'être dans l'archive, l'archive elle-même n'est jamais remplacée, les noms sont exacts."""

    def setUp(self):
        no_trash(self)
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        self.src = os.path.join(self.root, "proj")
        os.makedirs(self.src)
        for n, t in (("garde.txt", "a"), ("important.log", "b")):
            with open(os.path.join(self.src, n), "w") as f:
                f.write(t)

    def tearDown(self):
        self.tmp.cleanup()

    def test_link_stays_a_link_in_every_format(self):
        """Un dossier contient un raccourci vers un document privé, ailleurs : TAR et WIM emportaient le document (rapport de
        Codex)."""
        with open(os.path.join(self.root, "privé"), "w") as f:
            f.write("SECRET" * 20)
        os.symlink("../privé", os.path.join(self.src, "lien"))
        for fmt in "7z", "zip", "tar", "wim", "tar.gz":
            with self.subTest(fmt):
                out = os.path.join(self.root, "sac." + fmt)
                run(lambda j: archive.create(j, [self.src], out, archive.CreateOptions(fmt=fmt)))
                with self.assertRaises(FileNotFoundError):       # la cible, hors de l'archive, n'y est pas
                    dest = os.path.join(self.root, "sorti " + fmt)
                    run(lambda j: archive.extract(j, out, archive.ExtractOptions(dest=dest, subfolder="never")))
                    self.assertTrue(os.path.islink(os.path.join(dest, "proj/lien")) or not os.path.lexists(os.path.join(dest, "proj/lien")))
                    os.stat(os.path.join(dest, "proj/lien"))

    def test_names_that_look_like_patterns(self):
        """« image?.txt » emportait aussi image1.txt ; « sac?.zip » faisait extraire, et relire, sac1.zip ; et les exclusions
        voulues restent des motifs (rapport de Codex)."""
        import subprocess
        for name in "image1.txt", "image?.txt", "photo*.txt", "photos.txt", "x.log":
            with open(os.path.join(self.src, name), "w") as f:
                f.write(name)
        os.mkdir(os.path.join(self.src, "d*"))
        for name in "a.log", "a.txt":
            shutil.copy(os.path.join(self.src, "x.log"), os.path.join(self.src, "d*", name))
        sources = [os.path.join(self.src, n) for n in ("image?.txt", "photo*.txt", "d*")]
        for fmt in "7z", "zip", "tar", "wim", "tar.gz":
            for excludes in [], ["*.log"]:
                with self.subTest(fmt=fmt, excludes=excludes):
                    out = run(lambda j: archive.create(j, sources, os.path.join(self.root, "sac." + fmt), archive.CreateOptions(
                        fmt=fmt, excludes=excludes)))
                    self.assertEqual(sorted(e.path for e in archive.list_archive(out).entries),
                                     sorted(["d*", "d*/a.txt", "image?.txt", "photo*.txt"] + (["d*/a.log"] if not excludes else [])))
        for n, text in ("1", "autre"), ("?", "le bon"):
            with open(os.path.join(self.root, "dans" + n), "w") as f:
                f.write(text)
            subprocess.run(["7z", "a", "-spd", "z.zip", "dans" + n], cwd=self.root, check=True, stdout=subprocess.DEVNULL)
            os.rename(os.path.join(self.root, "z.zip"), os.path.join(self.root, f"lot{n}.zip"))
        lot, dest = os.path.join(self.root, "lot?.zip"), os.path.join(self.root, "dehors")
        self.assertEqual([e.path for e in archive.list_archive(lot).entries], ["dans?"])
        run(lambda j: archive.extract(j, lot, archive.ExtractOptions(dest=dest, subfolder="never")))
        self.assertEqual(os.listdir(dest), ["dans?"])
        with open(os.path.join(self.root, "lot1.zip"), "w") as f:
            f.write("abîmé")
        run(lambda j: archive.test(j, lot))

    def test_adding_a_name_that_looks_like_a_pattern(self):
        """Ajouter « image?.txt » à une archive ajoutait aussi son voisin image1.txt, par-dessus celui qu'elle contenait, peut-être le
        seul exemplaire (rapport de Codex)."""
        there = os.path.join(self.root, "avant")
        os.mkdir(there)
        for fmt in "7z", "zip", "tar", "wim":
            for name, near, inner in ("image?.txt", "image1.txt", ""), ("image*.txt", "images.txt", ""), ("image?.txt", "image1.txt", "là"):
                with self.subTest(fmt=fmt, name=name, inner=inner):
                    out = os.path.join(self.root, "sac." + fmt)
                    with contextlib.suppress(FileNotFoundError):
                        os.remove(out)
                    for folder, text in (there, "PRÉCIEUX"), (self.src, "voisin"):
                        with open(os.path.join(folder, near), "w") as f:
                            f.write(text)
                    with open(os.path.join(self.src, name), "w") as f:
                        f.write("choisi")
                    run(lambda j: archive.create(j, [os.path.join(there, near)], out, archive.CreateOptions(fmt=fmt)))
                    run(lambda j: archive.add_to_archive(j, out, [os.path.join(self.src, name)], inner))
                    dest = tempfile.mkdtemp(dir=self.root)
                    run(lambda j: archive.extract(j, out, archive.ExtractOptions(dest=dest, subfolder="never")))
                    found = {}
                    for top, _dirs, files in os.walk(dest):
                        for n in files:
                            with open(os.path.join(top, n)) as f:
                                found[os.path.relpath(os.path.join(top, n), dest)] = f.read()
                    self.assertEqual(found, {near: "PRÉCIEUX", os.path.join(inner, name): "choisi"})

    def test_edited_archive_checked_before_it_replaces_the_old_one(self):
        """Ajouter, supprimer, renommer… : la nouvelle archive prenait la place de l'ancienne sans avoir été relue. Réduite, ou sans
        le document qui n'était que là, il était perdu (rapport de Codex)."""
        doc, new = os.path.join(self.src, "seul.txt"), os.path.join(self.src, "nouveau.txt")
        dup = os.path.join(self.src, "x.txt")
        for path, text in (doc, "PRÉCIEUX" * 50), (new, "nouveau"), (dup, "autre"):
            with open(path, "w") as f:
                f.write(text)
        edits = {"ajouter": lambda j, a, pw: archive.add_to_archive(j, a, [new], "", pw),
                 "ajouter dedans": lambda j, a, pw: archive.add_to_archive(j, a, [new], "là/dedans", pw),
                 "supprimer": lambda j, a, pw: archive.delete_from_archive(j, a, ["x.txt"], pw),
                 "renommer": lambda j, a, pw: archive.rename_in_archive(j, a, "x.txt", "y.txt", pw),
                 "dossier": lambda j, a, pw: archive.new_folder_in_archive(j, a, "neuf", pw),
                 "mettre à jour": lambda j, a, pw: archive.create(j, [new], a, archive.CreateOptions(
                     fmt=a.rsplit(".")[-1], update_mode="add", password=pw))}
        ways = "réduite", "sans lui", "un autre à sa place", "un octet", "rien"
        fsync = fsinfo.fsync
        cases = [(f, "", e, w, late) for f in ("7z", "zip", "tar", "wim") for e in edits for w in ways for late in (False, True)]
        cases += [("zip", "a b", e, w, False) for e in edits for w in ways]
        for fmt, pw, edit, way, late in cases:
            if late and edit != "ajouter":
                continue
            with self.subTest(fmt=fmt, pw=pw, edit=edit, way=way, late=late):
                out, o, done = os.path.join(self.root, "sac." + fmt), archive.CreateOptions(fmt=fmt, password=pw), []
                with contextlib.suppress(FileNotFoundError):
                    os.remove(out)
                run(lambda j: archive.create(j, [doc, dup], out, o))
                other = tempfile.mkdtemp(dir=self.root)
                with open(os.path.join(other, "seul.txt"), "w") as f:
                    f.write("X" * os.path.getsize(doc))
                inside = [new, dup] + [os.path.join(other, "seul.txt")] * (way == "un autre à sa place")
                spare = os.path.join(other, "autre." + fmt)
                run(lambda j: archive.create(j, inside, spare, o))
                with open(out, "rb") as f:
                    before = f.read()

                def spoil(path):
                    if done or way == "rien" or os.path.isdir(path):
                        return fsync(path)
                    done.append(path)
                    if way == "réduite":
                        os.truncate(path, 7)
                    elif way == "un octet":
                        with open(path, "r+b") as f:
                            whole = f.read()
                            at = whole.find(b"PR") if fmt == "tar" else whole.find(b"seul.txt") + (42 if pw else 13) if fmt == "zip" else \
                                {"7z": 45, "wim": 220}[fmt]
                            f.seek(at)
                            f.write(bytes([whole[at] ^ 1]))
                    else:
                        shutil.copyfile(spare, path)
                    return fsync(path)
                with mock.patch.object(fsinfo, "fsync", spoil), mock.patch.object(fsinfo, "answers_late", lambda _p: late):
                    job = Job("", lambda j: edits[edit](j, out, pw)).run_sync()
                with open(out, "rb") as f:
                    same = f.read() == before
                self.assertEqual((job.state, same), ("done", False) if way == "rien" else ("failed", True), job.error)

    def test_hard_link_whose_file_is_removed(self):
        """TAR : supprimer un fichier dont un autre nom n'est qu'un lien physique laissait celui-ci vide, contenu perdu."""
        out = os.path.join(self.root, "s.tar")
        for name in "un", "deux":
            with self.subTest(name):
                for path in out, self.src + "/un", self.src + "/deux":
                    with contextlib.suppress(FileNotFoundError):
                        os.remove(path)
                with open(self.src + "/un", "w") as f:
                    f.write("PRÉCIEUX")
                os.link(self.src + "/un", self.src + "/deux")
                subprocess.run(["tar", "-cf", out, "un", "deux"], cwd=self.src, check=True)
                job = Job("", lambda j: archive.delete_from_archive(j, out, [name])).run_sync()
                self.assertEqual(job.state, "failed" if name == "un" else "done", job.error)
                dest = tempfile.mkdtemp(dir=self.root)
                run(lambda j: archive.extract(j, out, archive.ExtractOptions(dest=dest, subfolder="never")))
                with open(os.path.join(dest, "deux" if name == "un" else "un")) as f:
                    self.assertEqual(f.read(), "PRÉCIEUX")

    def test_sparse_file_of_a_pax_tar(self):
        """« tar --format=pax -S » (image de machine virtuelle) : 7-Zip n'en rend pas les vides, le fichier sort faux, et l'archive partait."""
        doc = os.path.join(self.src, "disque")
        with open(doc, "wb") as f:
            f.truncate(3000000)
            f.seek(2000000)
            f.write(b"PRECIEUX")
        with open(os.path.join(self.src, "suite"), "w") as f:       # le dernier volume n'est pas fait que de zéros
            f.write("suite " * 2000)
        for chunk in 0, 9000:                            # découpé, il partait encore (rapport de Codex)
            with self.subTest(chunk=chunk):
                out, dest = os.path.join(self.root, f"s{chunk}.tar"), tempfile.mkdtemp(dir=self.root)
                subprocess.run(["tar", "--format=pax", "-S", "-b1", "-cf", out, "disque", "suite"], cwd=self.src, check=True)
                parts = run(lambda j: tools.split_file(j, out, chunk, remove_original=True)) if chunk else [out]
                with mock.patch.object(fileops, "throw", lambda _j, items: list(items)):
                    job = Job("", lambda j: archive.extract(j, parts[0], archive.ExtractOptions(dest=dest, delete_after=True))).run_sync()
                found = [os.path.join(top, n) for top, _dirs, names in os.walk(dest) for n in names if n != "suite"]
                self.assertEqual((job.state, len(found)), ("done", 1), job.error)
                self.assertTrue(all(map(os.path.exists, parts)) or filecmp.cmp(doc, found[0], shallow=False))

    def test_two_names_that_7zip_writes_the_same(self):
        """« image, retour à la ligne, 1 », à trous, et « image_1 » : pris pour deux versions du même fichier, le premier ne comptait
        plus ; 7-Zip le rendait faux, et l'archive partait (rapport de Codex)."""
        with open(os.path.join(self.src, "image\n1"), "wb") as f:
            f.truncate(3000000)
            f.seek(2000000)
            f.write(b"PRECIEUX")
        for name, text in ("image_1", "ok"), ("suite", "suite " * 2000):
            with open(os.path.join(self.src, name), "w") as f:
                f.write(text)
        for fmt, chunk in ("tar", 0), ("tar.gz", 0), ("tar", 9000):
            with self.subTest(fmt=fmt, chunk=chunk):
                out, dest = os.path.join(self.root, f"s{chunk}.{fmt}"), tempfile.mkdtemp(dir=self.root)
                subprocess.run(["tar", "--format=pax", "-S", "-b1", "-caf", out, "image\n1", "image_1", "suite"], cwd=self.src, check=True)
                parts = run(lambda j: tools.split_file(j, out, chunk, remove_original=True)) if chunk else [out]
                with mock.patch.object(fileops, "throw", lambda _j, items: list(items)):
                    job = Job("", lambda j: archive.extract(j, parts[0], archive.ExtractOptions(dest=dest, delete_after=True))).run_sync()
                self.assertEqual((job.state, [p for p in parts if not os.path.exists(p)]), ("done", []), job.error)

    def test_valid_archive_with_the_wrong_file(self):
        """7-Zip rend une archive parfaitement valide, mais ce qui remplace paie.txt n'est pas ce qu'on lui a donné : elle prenait la
        place de l'ancienne (rapport de Codex). Un fichier modifié pendant l'ajout : l'ancienne version reste aussi."""
        folder, wrong, out = os.path.join(self.src, "Lot"), os.path.join(self.root, "faux", "Lot"), ""
        os.makedirs(folder), os.makedirs(wrong)

        def write(top, text, date=0):
            with open(os.path.join(top, "paie.txt"), "w") as f:
                f.write(text)
            os.utime(os.path.join(top, "paie.txt"), (1e9 + date, 1e9 + date))

        def update(mode):
            return lambda j: archive.create(j, [folder], out, archive.CreateOptions(fmt=fmt, update_mode=mode))
        ways = {"ajouter": lambda j: archive.add_to_archive(j, out, [folder]),
                "ajouter dedans": lambda j: archive.add_to_archive(j, out, [os.path.join(folder, "paie.txt")], "Lot")} | {
                    mode: update(mode) for mode in ("add", "update", "fresh", "sync")}
        real = Job.run_tool
        for fmt, (way, act), bad in itertools.product(("zip", "7z", "tar", "wim"), ways.items(), ("X", "X" * 1000, "", None)):
            with self.subTest(fmt=fmt, way=way, bad=bad and len(bad)):
                out = os.path.join(self.root, "sac." + fmt)
                write(folder, "PRÉCIEUX")
                with contextlib.suppress(FileNotFoundError):
                    os.remove(out)
                run(lambda j: archive.create(j, [folder], out, archive.CreateOptions(fmt=fmt)))
                write(folder, "N" * 1000, 100)
                write(wrong, bad or "", 100)
                before = open(out, "rb").read()

                def tool(job, argv, **kw):
                    text = real(job, argv, **kw)
                    new = next((a.split("!", 1)[1] for a in argv if a.startswith("-u") and "!" in a), "")
                    if new and bad:
                        os.remove(new)
                        subprocess.run(["7z", "a", "-t" + fmt, new, "Lot"], cwd=os.path.dirname(wrong), check=True, stdout=subprocess.DEVNULL)
                    elif new and bad is None:            # il écrivait dedans pendant que 7-Zip le lisait
                        write(folder, "Z" * 1000, 200)
                    return text
                with mock.patch.object(Job, "run_tool", tool):
                    job = Job("", act).run_sync()
                now = open(out, "rb").read()
                self.assertEqual((job.state, now == before), ("done", False) if bad == "" else ("failed", True), job.error)

    def test_unreadable_replacement_keeps_the_old_one(self):
        """Une nouvelle version illisible de paie.txt : l'ajout échouait, mais l'ancienne, seul exemplaire, avait déjà quitté l'archive
        (rapport de Codex)."""
        here = shutil.which("7z") or shutil.which("7zz")
        plain = os.path.join(self.root, "7z")               # root passe outre les droits : sans ce privilège
        with open(plain, "w") as f:
            f.write(f"""#!/bin/sh\nexec setpriv --bounding-set -dac_override,-dac_read_search --inh-caps -all {here} "$@"\n""")
        os.chmod(plain, 0o755)
        folder = os.path.join(self.src, "Lot")
        os.mkdir(folder)
        doc, other = os.path.join(folder, "paie.txt"), os.path.join(folder, "autre.txt")

        def update(mode, **more):
            return lambda j, a: archive.create(j, [folder], a, archive.CreateOptions(fmt=a.rsplit(".")[-1], update_mode=mode, **more))
        ways = {"ajouter": lambda j, a: archive.add_to_archive(j, a, [folder]),
                "ajouter dedans": lambda j, a: archive.add_to_archive(j, a, [doc], "Lot")} | {
                    mode: update(mode) for mode in ("add", "update", "fresh", "sync")} | {"exclusion": update("add", excludes=["*.bak"])}
        for fmt in "zip", "7z", "tar", "wim":
            for way, act in ways.items():
                for closed in True, False:
                    with self.subTest(fmt=fmt, way=way, closed=closed):
                        out = os.path.join(self.root, "sac." + fmt)
                        with contextlib.suppress(FileNotFoundError):
                            os.remove(out)
                        for path in doc, other:
                            with contextlib.suppress(FileNotFoundError):
                                os.remove(path)
                            with open(path, "w") as f:
                                f.write("PRÉCIEUX")
                            os.utime(path, (1e9, 1e9))
                        run(lambda j: archive.create(j, [folder], out, archive.CreateOptions(fmt=fmt)))
                        with open(doc, "w") as f:
                            f.write("nouveau")
                        os.chmod(doc, 0 if closed else 0o644)
                        with mock.patch.object(archive, "_7z", lambda: plain if os.geteuid() == 0 else here):
                            job = Job("", lambda j: act(j, out)).run_sync()
                        self.assertEqual(job.state, "failed" if closed else "done", job.error)
                        dest = tempfile.mkdtemp(dir=self.root)
                        run(lambda j: archive.extract(j, out, archive.ExtractOptions(dest=dest, subfolder="never")))
                        with open(os.path.join(dest, "Lot/paie.txt")) as f:
                            self.assertEqual(f.read(), "PRÉCIEUX" if closed else "nouveau")

    def test_control_characters_in_a_name(self):
        """Un retour chariot (ou \x85…) dans un nom : le sommaire de 7-Zip était coupé là, l'élément introuvable."""
        odd = ["a\rb", "a\x85b", "a\x0bb", "a\u2028b", "a\tb", "a\nb"]
        for name in odd:
            with open(os.path.join(self.src, name), "w") as f:
                f.write(name)
        for fmt in "7z", "zip", "tar", "wim":
            with self.subTest(fmt):
                out = os.path.join(self.root, "s." + fmt)
                run(lambda j: archive.create(j, [os.path.join(self.src, n) for n in odd], out, archive.CreateOptions(fmt=fmt)))
                self.assertEqual({e.path for e in archive.list_archive(out).entries}, {n.replace("\n", "_") for n in odd})
                run(lambda j: archive.add_to_archive(j, out, [os.path.join(self.src, n) for n in odd]))
                run(lambda j: archive.delete_from_archive(j, out, [odd[0]]))
                self.assertEqual(len(archive.list_archive(out).entries), len(odd) - 1)

    def test_a_link_is_not_compressed_alone(self):
        """Compresser un raccourci en GZ emportait le document visé, et « supprimer après » retirait le raccourci (rapport de Codex)."""
        target, link = os.path.join(self.src, "garde.txt"), os.path.join(self.src, "lien")
        os.symlink("garde.txt", link)
        for fmt in "gz", "bz2", "xz":
            for delete in False, True:
                with self.subTest(fmt=fmt, delete=delete):
                    job = Job("", lambda j: archive.create(j, [link], link + "." + fmt, archive.CreateOptions(
                        fmt=fmt, delete_after=delete))).run_sync()
                    self.assertEqual((job.state, os.path.islink(link), os.path.exists(target), os.path.exists(link + "." + fmt)),
                                     ("failed", True, True, False))
                    self.assertIn("TAR.GZ", str(job.error))

    def test_braces_in_the_name(self):
        """« sac{tof}.zip » : KeyError à l'extraction (rapport de Codex) ; de même pour un dossier, et pour chaque sorte de volumes."""
        folder = os.path.join(self.root, "Lot {0} {tof}")
        os.mkdir(folder)
        for fmt, volume in ("zip", ""), ("7z", "300"), ("tar.gz", "300"), ("tar", ""):
            with self.subTest(fmt=fmt, volume=volume):
                with open(os.path.join(self.src, "gros"), "wb") as f:
                    f.write(os.urandom(700))
                out = os.path.join(folder, "sac{tof}{}." + fmt)
                run(lambda j: archive.create(j, [self.src], out, archive.CreateOptions(fmt=fmt, volume_size=volume)))
                first, dest = out + ".001" * bool(volume), os.path.join(self.root, "sorti {x}" + fmt)
                if fmt == "tar.gz":
                    first = run(lambda j: tools.join_files(j, first))
                run(lambda j: archive.extract(j, first, archive.ExtractOptions(dest=dest, subfolder="never", delete_after=True)))
                self.assertEqual((sorted(os.listdir(dest + "/proj")), os.path.exists(first)), (["garde.txt", "gros", "important.log"], False))
        for names in ["a{x}.part1.rar", "a{x}.part2.rar"], ["b{x}.rar", "b{x}.r00"], ["c{x}.z01", "c{x}.zip"]:
            for name in names:
                open(os.path.join(folder, name), "w").close()
            asked = next(n for n in names if n.endswith(("1.rar", "b{x}.rar", ".zip")))
            self.assertEqual(archive.volume_set(os.path.join(folder, asked)), [os.path.join(folder, n) for n in names])

    def test_compress_rechecks_output_before_deleting_sources(self):
        from pathlib import Path
        from unittest.mock import patch

        for fmt, action in (("zip", "replace"), ("tar.gz", "edit"), ("zip", "cancel"),
                            ("7z", "missing_part"), ("tar.gz", "missing_part")):
            with self.subTest(fmt=fmt, action=action), tempfile.TemporaryDirectory() as d:
                src = Path(d, "photo.bin")
                data = os.urandom(50000)
                src.write_bytes(data)
                out = Path(d, "photo." + fmt)
                multi = action == "missing_part"
                opts = archive.CreateOptions(fmt=fmt, delete_after=True, volume_size="20k" if multi else "")
                job = Job("test", lambda j: archive.create(j, [str(src)], str(out), opts))

                events = []

                def flush(path):
                    if multi and out.exists():
                        return  # première synchronisation du découpage interne
                    if action == "replace":
                        other = Path(d, "autre")
                        other.write_bytes(b"autre")
                        other.replace(out)
                    elif action == "edit":
                        out.write_bytes(b"modification")
                    elif action == "cancel":
                        job.cancel()
                    else:
                        Path(str(out) + ".002").unlink()
                    events.append(action)

                with patch("odysseus.backend.fileops.flush_to_disk", flush):
                    job.run_sync()
                self.assertEqual(events, [action], job.error)
                self.assertTrue(src.exists(), "source supprimée")
                self.assertEqual(src.read_bytes(), data)
                self.assertEqual(job.state, "cancelled" if action == "cancel" else "failed")
                if action == "replace":
                    self.assertEqual(out.read_bytes(), b"autre")

    def test_compress_preserves_changed_sources(self):
        from pathlib import Path
        from unittest.mock import patch

        for fmt in ("zip", "tar.gz"):
            for action in ("add", "edit", "replace"):
                with self.subTest(fmt=fmt, action=action), tempfile.TemporaryDirectory() as d:
                    folder = Path(d, "projet")
                    nested = folder / "sous"
                    nested.mkdir(parents=True)
                    old = nested / "note"
                    old.write_bytes(b"avant")
                    changed = nested / "nouveau" if action == "add" else old
                    source = old if action == "replace" else folder
                    out = Path(d, "projet." + fmt)
                    opts = archive.CreateOptions(fmt=fmt, delete_after=True)

                    def flush(path):
                        if action == "replace":
                            other = Path(d, "autre")
                            other.write_bytes(b"apres")
                            other.replace(old)
                        else:
                            changed.write_bytes(b"nouvelle version")

                    with patch("odysseus.backend.fileops.flush_to_disk", flush):
                        job = Job("test", lambda j: archive.create(j, [str(source)], str(out), opts)).run_sync()
                    self.assertTrue(out.is_file(), job.error)
                    self.assertTrue(changed.exists(), "version non archivée supprimée")
                    self.assertEqual(changed.read_bytes(), b"apres" if action == "replace" else b"nouvelle version")
                    self.assertEqual(job.state, "done", job.error)
                    self.assertTrue(job.sources_kept)
                    self.assertTrue(job.sources_kept_reason)

    def test_compress_preserves_late_arrival(self):
        from pathlib import Path
        from unittest.mock import patch

        late = Path(self.src, "nouveau")
        note = Path(self.src, "garde.txt")
        remove = archive._remove_sources

        def arrive(*args, **kwargs):
            late.write_bytes(b"nouveau")
            note.write_bytes(b"derniere version")
            remove(*args, **kwargs)

        with patch.object(archive, "_remove_sources", arrive):
            job = Job("", lambda j: archive.create(j, [self.src], os.path.join(self.root, "proj.zip"),
                                                   archive.CreateOptions(fmt="zip", delete_after=True))).run_sync()
        self.assertTrue(late.exists())
        self.assertEqual(late.read_bytes(), b"nouveau")
        self.assertEqual(note.read_bytes(), b"derniere version")
        self.assertFalse(Path(self.src, "important.log").exists())
        self.assertEqual([p for p, _why in fileops.trail(job).errors], [self.src])

    def test_compress_still_open(self):
        """Un programme écrit encore dans un des fichiers (téléchargement, enregistrement) : l'archive n'en a que le début.
        Sans corbeille, l'original partait pour de bon, avec tout ce qui y arrivait ensuite."""
        note = os.path.join(self.src, "garde.txt")
        with open(note, "ab") as program:
            job = Job("", lambda j: archive.create(j, [self.src], os.path.join(self.root, "proj.zip"),
                                                   archive.CreateOptions(fmt="zip", delete_after=True))).run_sync()
            program.write(b", la suite")
        with open(note, "rb") as f:
            self.assertTrue(f.read().endswith(b", la suite"))
        self.assertFalse(os.path.exists(os.path.join(self.src, "important.log")))
        self.assertEqual([p for p, _why in fileops.trail(job).errors], [self.src])

    def test_compress_hard_links(self):
        from pathlib import Path
        from unittest.mock import patch

        for action in ("normal", "edit"):
            with self.subTest(action=action), tempfile.TemporaryDirectory() as d:
                folder = Path(d, "projet")
                nested = folder / "sous"
                nested.mkdir(parents=True)
                outside = Path(d, "externe")
                outside.write_bytes(b"avant")
                first = nested / "a"
                second = folder / "b"
                os.link(outside, first)
                os.link(outside, second)
                ask_server = archive.fsinfo.ask_server

                def between(path, *args):        # le premier vient de partir ; pas pendant : on attendrait notre propre bail
                    if action == "edit" and path == str(second) and not first.exists():
                        outside.write_bytes(b"nouvelle version")
                    return ask_server(path, *args)

                with patch.object(archive.fsinfo, "ask_server", between):
                    run(lambda j: archive.create(j, [str(folder)], str(Path(d, "projet.zip")),
                                                 archive.CreateOptions(fmt="zip", delete_after=True)))
                self.assertFalse(first.exists())
                if action == "normal":
                    self.assertFalse(folder.exists(), "second lien laissé après compression")
                    self.assertEqual(outside.read_bytes(), b"avant")
                else:
                    self.assertEqual(second.read_bytes(), b"nouvelle version")
                    self.assertTrue(second.samefile(outside))

    def test_create_each_keeps_warning_for_actual_output(self):
        from pathlib import Path
        from unittest.mock import patch

        first = Path(self.root, "note.txt")
        second = Path(self.root, "autre.txt")
        first.write_bytes(b"avant")
        second.write_bytes(b"autre")
        sources = [str(first), str(second)]
        opts = archive.CreateOptions(fmt="zip", delete_after=True)
        taken = Path(archive.default_output([str(first)], "zip"))
        taken.write_bytes(b"archive existante")

        def flush(path):
            if first.read_bytes() == b"avant":
                first.write_bytes(b"apres")

        with patch("odysseus.backend.fileops.flush_to_disk", flush):
            job = Job("test", lambda j: archive.create_each(j, sources, self.root, opts)).run_sync()
        self.assertEqual(job.state, "done", job.error)
        self.assertEqual(first.read_bytes(), b"apres")
        self.assertFalse(second.exists())
        self.assertEqual(taken.read_bytes(), b"archive existante")
        self.assertNotEqual(job.result[0], str(taken))
        warnings = getattr(job, "archive_warnings", [])
        self.assertEqual(len(warnings), 1)
        path, skipped, kept, reason = warnings[0]
        self.assertEqual(path, job.result[0])
        self.assertEqual(skipped, [])
        self.assertTrue(kept and reason)

    def test_create_each_reports_skipped_files_before_failure(self):
        from unittest.mock import patch

        def create(sub, sources, out, opts):
            if sources == ["dernier"]:
                raise OSError("arrêt du lot")
            sub.skipped_files = [("note.txt", "illisible")]
            return out

        with patch.object(archive, "create", create):
            job = Job("test", lambda j: archive.create_each(
                j, ["a", "b", "dernier"], self.root, archive.CreateOptions(fmt="zip"))).run_sync()
        self.assertEqual(job.state, "failed")
        warnings = getattr(job, "archive_warnings", [])
        self.assertEqual(len(warnings), 2)
        self.assertNotEqual(warnings[0][0], warnings[1][0])
        for _, skipped, kept, reason in warnings:
            self.assertEqual(skipped, [("note.txt", "illisible")])
            self.assertFalse(kept or reason)

    def test_excludes_keep_sources(self):
        for fmt in ("7z", "tar.gz"):
            with self.subTest(fmt=fmt):
                out = os.path.join(self.root, "x." + fmt)
                j = Job("c", lambda j: archive.create(j, [self.src], out, archive.CreateOptions(
                    fmt=fmt, excludes=["*.log"], delete_after=True))).run_sync()
                self.assertEqual(j.state, "done", j.error)
                self.assertTrue(os.path.exists(os.path.join(self.src, "important.log")),
                                "fichier exclu supprimé alors qu'il n'est pas dans l'archive")
                self.assertTrue(getattr(j, "sources_kept_reason", ""))

    def test_fresh_keeps_sources(self):
        out = os.path.join(self.root, "bk.7z")
        run(lambda j: archive.create(j, [os.path.join(self.src, "garde.txt")], out,
                                     archive.CreateOptions(fmt="7z")))
        both = [os.path.join(self.src, "garde.txt"), os.path.join(self.src, "important.log")]
        run(lambda j: archive.create(j, both, out, archive.CreateOptions(
            fmt="7z", update_mode="fresh", delete_after=True)))
        self.assertTrue(all(os.path.exists(p) for p in both))

    def test_output_inside_source(self):
        out = os.path.join(self.src, "proj.7z")
        j = Job("c", lambda j: archive.create(j, [self.src], out, archive.CreateOptions(
            fmt="7z", delete_after=True))).run_sync()
        self.assertEqual(j.state, "done", j.error)
        self.assertTrue(os.path.exists(j.result) and os.path.exists(os.path.join(self.src, "garde.txt")))

    def test_archive_containing_itself(self):
        """« data.zip » qui contient « data.zip » : l'archive n'est jamais écrasée, et « supprimer
        après » ne retire qu'elle, jamais la copie extraite."""
        inner_dir = os.path.join(self.root, "inner")
        os.makedirs(inner_dir)
        with open(os.path.join(inner_dir, "data.zip"), "w") as f:
            f.write("contenu intérieur")
        arc = os.path.join(self.root, "data.zip")
        run(lambda j: archive.create(j, [os.path.join(inner_dir, "data.zip")], arc + ".tmp.zip",
                                     archive.CreateOptions(fmt="zip")))
        for mode in ("overwrite", "rename_existing"):
            with self.subTest(mode=mode):
                shutil.copy(arc + ".tmp.zip", arc)
                j = Job("x", lambda j: archive.extract(j, arc, archive.ExtractOptions(
                    subfolder="smart", overwrite=mode, delete_after=True))).run_sync()
                self.assertEqual(j.state, "done", j.error)
                left = [n for n in os.listdir(self.root) if n.startswith("data")]
                contents = [open(os.path.join(self.root, n)).read() for n in left if n != "data.zip.tmp.zip"]
                self.assertIn("contenu intérieur", contents, f"copie extraite perdue ({left})")
                for n in left:
                    if n != "data.zip.tmp.zip":
                        os.remove(os.path.join(self.root, n))

    def test_names_are_not_wildcards(self):
        os.makedirs(os.path.join(self.root, "w"))
        for n in ("*.txt", "abc.txt"):
            with open(os.path.join(self.root, "w", n), "w") as f:
                f.write(n)
        arc = os.path.join(self.root, "w.7z")
        run(lambda j: archive.create(j, [os.path.join(self.root, "w", "*.txt"),
                                         os.path.join(self.root, "w", "abc.txt")], arc,
                                     archive.CreateOptions(fmt="7z")))
        run(lambda j: archive.delete_from_archive(j, arc, ["*.txt"]))
        names = {e.path for e in archive.list_archive(arc).entries}
        self.assertEqual(names, {"abc.txt"})


class DotTarDeleteTest(unittest.TestCase):
    """tar fait avec « . » (tar -cf x.tar .) : 7-Zip « supprimait » sans rien supprimer et répondait OK.
    Suppression par GNU tar (noms exacts, sans jokers), et filet : un élément resté = une erreur."""

    def setUp(self):
        if not shutil.which("tar"):
            self.skipTest("GNU tar indisponible")
        self.root = tempfile.mkdtemp(prefix="odysseus-dottar-")
        self.addCleanup(shutil.rmtree, self.root, True)
        src = os.path.join(self.root, "src")
        os.makedirs(os.path.join(src, "sous"))
        for name, text in (("a.txt", "a"), ("b.txt", "b"), ("*.txt", "joker"), ("sous/c.txt", "c")):
            with open(os.path.join(src, name), "w") as f:
                f.write(text)
        self.tar = os.path.join(self.root, "x.tar")
        import subprocess
        subprocess.run(["tar", "-cf", self.tar, "."], cwd=src, check=True)

    def names(self):
        return {e.path for e in archive.list_archive(self.tar).entries}

    def test_delete_files_and_folder(self):
        self.assertIn("./a.txt", self.names())
        run(lambda j: archive.delete_from_archive(j, self.tar, ["./a.txt", "./sous", "./*.txt"]))
        left = self.names()
        self.assertNotIn("./a.txt", left)
        self.assertFalse(any(n.startswith("./sous") for n in left), left)
        self.assertNotIn("./*.txt", left)
        self.assertIn("./b.txt", left)              # « *.txt » est un nom, pas un joker
        self.assertEqual(sorted(os.listdir(self.root)), ["src", "x.tar"])     # aucune copie laissée

    def test_symlinked_archive_stays_link(self):
        """Archive ouverte par un lien (dotfiles, dossier synchronisé) : la vraie archive est modifiée, le lien reste."""
        os.chmod(self.tar, 0o640)
        link_dir = os.path.join(self.root, "liens")
        os.makedirs(link_dir)
        link = os.path.join(link_dir, "x.tar")
        os.symlink(self.tar, link)
        run(lambda j: archive.delete_from_archive(j, link, ["./a.txt"]))
        self.assertTrue(os.path.islink(link))
        self.assertEqual(os.readlink(link), self.tar)
        left = self.names()                          # la vraie archive, lue sans passer par le lien
        self.assertNotIn("./a.txt", left)
        self.assertIn("./b.txt", left)
        self.assertEqual(os.stat(self.tar).st_mode & 0o777, 0o640)
        self.assertEqual(os.listdir(link_dir), ["x.tar"])                       # aucune copie laissée
        self.assertEqual(sorted(os.listdir(self.root)), ["liens", "src", "x.tar"])

    def test_delete_concurrent_update(self):
        """Un ajout extérieur pendant la suppression ne doit pas disparaître avec la copie de travail."""
        import subprocess
        from pathlib import Path
        from unittest.mock import patch

        src = Path(self.root, "src")
        (src / "ajout").write_text("à conserver")
        sync = os.fsync
        appended = False

        def append_during_sync(fd):
            nonlocal appended
            sync(fd)
            if not appended:
                appended = True
                subprocess.run(["tar", "-rf", self.tar, "./ajout"], cwd=src, check=True)

        with patch.object(os, "fsync", append_during_sync):
            j = Job("test", lambda j: archive.delete_from_archive(j, self.tar, ["./a.txt"])).run_sync()
        self.assertIn("./ajout", self.names())
        self.assertIn("./a.txt", self.names())
        self.assertEqual(j.state, "failed")
        self.assertEqual(sorted(os.listdir(self.root)), ["src", "x.tar"])

    def test_cancel_delete_during_sync(self):
        from pathlib import Path
        from unittest.mock import patch

        before = Path(self.tar).read_bytes()
        j = Job("test", lambda job: archive.delete_from_archive(job, self.tar, ["./a.txt"]))
        sync = os.fsync

        def cancel_during_sync(fd):
            sync(fd)
            j.cancel()

        with patch.object(os, "fsync", cancel_during_sync):
            j.run_sync()
        self.assertEqual(Path(self.tar).read_bytes(), before)
        self.assertEqual(j.state, "cancelled")
        self.assertEqual(sorted(os.listdir(self.root)), ["src", "x.tar"])

    def test_silent_noop_is_reported(self):
        """Filet : 7-Zip sans la correction (sa réponse « OK » sans rien supprimer) → erreur, pas un succès."""
        real = archive._dot_tar
        archive._dot_tar = lambda *_a: False
        try:
            j = Job("test", lambda j: archive.delete_from_archive(j, self.tar, ["./a.txt"])).run_sync()
        finally:
            archive._dot_tar = real
        self.assertNotEqual(j.state, "done")
        self.assertIn("a.txt", str(j.error))
        self.assertIn("./a.txt", self.names())      # rien n'a bougé


class AuditListingTest(unittest.TestCase):
    """Audit : les noms de la liste sont ceux de l'archive (espaces, octets non UTF-8, « ./ »)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def _roundtrip(self, arc, src_dir, names):
        listing = archive.list_archive(arc)
        paths = {e.name: e.path for e in listing.entries}
        for n in names:
            with self.subTest(name=n):
                self.assertIn(n, paths, sorted(paths))
                out = tempfile.mkdtemp(dir=self.root)
                run(lambda j: archive.extract(j, arc, archive.ExtractOptions(
                    dest=out, subfolder="never", files=[paths[n]])))
                self.assertEqual(os.listdir(out), [n])

    def test_spaces_and_bytes(self):
        src = os.path.join(self.root, "src")
        os.makedirs(src)
        names = ["  lead.txt", "trail.txt ", os.fsdecode(b"caf\xe9.txt")]
        for n in names:
            with open(os.path.join(src, n), "w") as f:
                f.write("x")
        tar = os.path.join(self.root, "n.tar")
        import subprocess
        subprocess.run(["tar", "-cf", tar, "-C", src] + names, check=True)
        self._roundtrip(tar, src, names)
        arc7 = os.path.join(self.root, "n.7z")
        run(lambda j: archive.create(j, [os.path.join(src, n) for n in names[:2]], arc7,
                                     archive.CreateOptions(fmt="7z")))
        self._roundtrip(arc7, src, names[:2])

    def test_dot_prefix_tar(self):
        """« tar -cf x.tar . » : pas de faux dossier « . », ses éléments s'extraient."""
        src = os.path.join(self.root, "src")
        os.makedirs(os.path.join(src, "sub"))
        for n in ("abc.txt", "sub/in.txt"):
            with open(os.path.join(src, n), "w") as f:
                f.write("x")
        tar = os.path.join(self.root, "dot.tar")
        import subprocess
        subprocess.run(["tar", "-cf", tar, "-C", src, "."], check=True)
        listing = archive.list_archive(tar)
        self.assertEqual(sorted(e.name for e in listing.top_level()), ["abc.txt", "sub"])
        self.assertEqual([e.name for e in listing.children("./sub")], ["in.txt"])
        self._roundtrip(tar, src, ["abc.txt", "sub"])
        # « Remonter » depuis « ./sub » arrive sur « . » : c'est la racine, pas une page vide
        self.assertEqual(sorted(e.name for e in listing.children(".")), ["abc.txt", "sub"])


class AuditLinksTest(unittest.TestCase):
    def test_links_stored_as_links(self):
        """Audit : un lien « up -> .. » dans le dossier compressé n'est pas suivi (archive sans fin)."""
        with tempfile.TemporaryDirectory() as root:
            src = os.path.join(root, "proj")
            os.makedirs(src)
            with open(os.path.join(src, "a.txt"), "w") as f:
                f.write("a")
            os.symlink("..", os.path.join(src, "up"))
            os.symlink("a.txt", os.path.join(src, "lien"))
            for fmt in ("7z", "zip"):
                with self.subTest(fmt=fmt):
                    out = os.path.join(root, "p." + fmt)
                    run(lambda j: archive.create(j, [src], out, archive.CreateOptions(fmt=fmt)))
                    names = sorted(e.path for e in archive.list_archive(out).entries)
                    self.assertEqual(names, ["proj", "proj/a.txt", "proj/lien", "proj/up"])
                    dest = tempfile.mkdtemp(dir=root)
                    run(lambda j: archive.extract(j, out, archive.ExtractOptions(dest=dest, subfolder="never")))
                    # « up -> .. » est écarté à l'extraction (lien dangereux, voir test_archive_safety)
                    self.assertEqual(os.readlink(os.path.join(dest, "proj", "lien")), "a.txt")


class AuditDragCacheTest(unittest.TestCase):
    def test_cache_keeps_only_selection_and_given(self):
        """Audit : changer de sélection ne fait plus grossir le cache du glisser sans fin."""
        from odysseus.ui.archive_drag import DragCache
        with tempfile.TemporaryDirectory() as root:
            def extracted(name):
                folder = tempfile.mkdtemp(dir=root)
                p = os.path.join(folder, name)
                with open(p, "w") as f:
                    f.write(name)
                return p
            d = DragCache(lambda: (None, "", None), lambda m: None)
            a, b, c = extracted("a"), extracted("b"), extracted("c")
            d._store({"a": a}, keep=["a"])
            d.given.add(a)                       # déjà glissé : Nautilus peut encore le copier
            d._store({"b": b}, keep=["b"])
            d._store({"c": c}, keep=["c"])
            self.assertTrue(os.path.exists(a), "élément glissé gardé")
            self.assertFalse(os.path.exists(b), "ancienne sélection jamais glissée : retirée")
            self.assertTrue(os.path.exists(c))
            self.assertEqual(set(d.cache), {"a", "c"})


class AuditVolumesTest(unittest.TestCase):
    def test_volume_sets(self):
        with tempfile.TemporaryDirectory() as d:
            def touch(*names):
                for n in names:
                    open(os.path.join(d, n), "w").close()
                return [os.path.join(d, n) for n in names]
            self.assertEqual(archive.volume_set(touch("a.7z.001", "a.7z.002")[0]), touch("a.7z.001", "a.7z.002"))
            parts = touch("mv.part1.rar", "mv.part2.rar", "mv.part3.rar")
            self.assertEqual(archive.volume_set(parts[0]), parts)
            parts = touch("w.part01.rar", "w.part02.rar")
            self.assertEqual(archive.volume_set(parts[0]), parts)
            z = touch("sp.z01", "sp.z02", "sp.zip")
            self.assertEqual(archive.volume_set(z[2]), z)
            old = touch("o.rar", "o.r00", "o.r01")
            self.assertEqual(archive.volume_set(old[0]), old)
            self.assertEqual(archive.volume_set(touch("seul.zip")[0]), [os.path.join(d, "seul.zip")])


class AuditFailedExtractTest(unittest.TestCase):
    def test_failed_extract_leaves_no_empty_folder(self):
        with tempfile.TemporaryDirectory() as d:
            arc = os.path.join(d, "abime.7z")
            with open(arc, "wb") as f:
                f.write(b"7z\xbc\xaf\x27\x1c" + os.urandom(200))
            j = Job("x", lambda j: archive.extract(j, arc, archive.ExtractOptions(subfolder="always"))).run_sync()
            self.assertNotEqual(j.state, "done")
            self.assertEqual(os.listdir(d), ["abime.7z"])


class Audit3ArchiveTest(unittest.TestCase):
    """Audit 2026 (archives) : chaque cas échouait sur l'ancien code."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = self.tmp.name
        self.arc = os.path.join(self.d, "a.7z")
        seed = os.path.join(self.d, "seed")
        with open(seed, "w") as f:
            f.write("s")
        run(lambda j: archive.create(j, [seed], self.arc, archive.CreateOptions(fmt="7z")))

    def tearDown(self):
        self.tmp.cleanup()

    def _names(self):
        return sorted(e.path for e in archive.list_archive(self.arc).entries)

    def test_same_name_twice_refused_original_kept(self):
        for sub, text in (("A", "contenu A"), ("B", "contenu B")):
            os.makedirs(os.path.join(self.d, sub))
            with open(os.path.join(self.d, sub, "notes.txt"), "w") as f:
                f.write(text)
        j = Job("t", lambda j: archive.add_to_archive(
            j, self.arc, [os.path.join(self.d, "A", "notes.txt"), os.path.join(self.d, "B", "notes.txt")],
            "sous")).run_sync()
        self.assertNotEqual(j.state, "done")
        with open(os.path.join(self.d, "A", "notes.txt")) as f:
            self.assertEqual(f.read(), "contenu A")          # avant : écrasé par le contenu de B

    def test_links_stored_as_links_root_and_subfolder(self):
        proj = os.path.join(self.d, "proj")
        os.makedirs(proj)
        with open(os.path.join(proj, "f"), "w") as f:
            f.write("x")
        os.symlink("..", os.path.join(proj, "up"))
        run(lambda j: archive.add_to_archive(j, self.arc, [proj], ""))
        run(lambda j: archive.add_to_archive(j, self.arc, [proj], "dedans"))
        names = self._names()
        self.assertIn("proj/up", names)
        self.assertIn("dedans/proj/up", names)
        self.assertFalse(any("up/" in n for n in names), names)     # avant : proj/up/proj/up/… sur 40 niveaux
        self.assertFalse(any(n.startswith(".odysseus-stage") for n in os.listdir(self.d)))

    def test_two_adds_at_once_both_kept(self):
        files = []
        for name in ("un", "deux"):
            p = os.path.join(self.d, name)
            with open(p, "wb") as f:
                f.write(os.urandom(3_000_000))
            files.append(p)
        jobs = [Job("t", lambda j, p=p: archive.add_to_archive(j, self.arc, [p], "")) for p in files]
        for j in jobs:
            j.start()
        for j in jobs:
            j.wait()
        self.assertEqual([j.state for j in jobs], ["done", "done"])
        self.assertEqual(self._names(), ["deux", "seed", "un"])

    def test_backslash_in_tar_name_is_a_name(self):
        import io
        import tarfile
        tar = os.path.join(self.d, "bs.tar")
        with tarfile.open(tar, "w") as t:
            ti = tarfile.TarInfo("a\\b.txt")
            ti.size = 6
            t.addfile(ti, io.BytesIO(b"secret"))
        self.assertEqual([e.path for e in archive.list_archive(tar).entries], ["a\\b.txt"])
        out = run(lambda j: archive.extract_to_temp(j, tar, ["a\\b.txt"]))
        with open(os.path.join(out, "a\\b.txt")) as f:
            self.assertEqual(f.read(), "secret")
        shutil.rmtree(out)
        run(lambda j: archive.delete_from_archive(j, tar, ["a\\b.txt"]))

    def test_nested_copy_is_read_only(self):
        self.assertTrue(archive.modifiable(self.arc))
        inner = os.path.join(tempfile.gettempdir(), "odysseus-view-xyz", "inner.zip")
        self.assertTrue(archive.opened_from_archive(inner))
        self.assertFalse(archive.modifiable(inner))


class AskConflictExtractTest(unittest.TestCase):
    """Fenêtre d'archive (demande de Tof) : un élément déjà présent → la question des copies (Remplacer /
    Fusionner / Garder les deux / Ignorer), plus de « nom (2) » d'office."""

    def setUp(self):
        import zipfile
        no_trash(self)
        self.d = tempfile.mkdtemp()
        self.arc = os.path.join(self.d, "lot.zip")
        with zipfile.ZipFile(self.arc, "w") as z:
            z.writestr("projet/a.txt", "nouveau a")
            z.writestr("projet/b.txt", "nouveau b")
            z.writestr("note.txt", "nouvelle note")
        self.dest = os.path.join(self.d, "dest")
        os.makedirs(os.path.join(self.dest, "projet"))
        for rel, text in (("projet/a.txt", "ancien a"), ("projet/garde.txt", "à moi"), ("note.txt", "ancienne")):
            with open(os.path.join(self.dest, rel), "w") as f:
                f.write(text)

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def read(self, rel):
        with open(os.path.join(self.dest, rel)) as f:
            return f.read()

    def run_ask(self, answers, files=(), subfolder="never"):
        asked = []

        def ask(c):
            asked.append((os.path.relpath(c.dst, self.dest), c.src_is_dir and c.dst_is_dir))
            return answers[os.path.basename(c.dst)]
        o = archive.ExtractOptions(dest=self.dest, subfolder=subfolder, overwrite="ask", ask=ask, files=list(files))
        j = Job("x", lambda j: archive.extract(j, self.arc, o)).run_sync()
        return j, asked

    def test_merge_and_replace(self):
        j, asked = self.run_ask({"projet": ("merge", False), "a.txt": ("replace", False), "note.txt": ("replace", False)})
        self.assertEqual(j.state, "done", j.error)
        self.assertIn(("projet", True), asked, "dossier : Fusionner ? demandé")
        self.assertIn(("projet/a.txt", False), asked)
        self.assertEqual(self.read("projet/a.txt"), "nouveau a")
        self.assertEqual(self.read("projet/b.txt"), "nouveau b")
        self.assertEqual(self.read("projet/garde.txt"), "à moi", "fusion : rien de l'existant perdu")
        self.assertEqual(self.read("note.txt"), "nouvelle note")
        self.assertEqual(sorted(os.listdir(self.dest)), ["note.txt", "projet"], "ni « (2) » ni dossier caché")

    def test_keep_both_and_skip(self):
        j, _ = self.run_ask({"projet": ("rename", False), "note.txt": ("skip", False)})
        self.assertEqual(j.state, "done", j.error)
        self.assertEqual(sorted(os.listdir(self.dest)), ["note.txt", "projet", "projet (2)"])
        self.assertEqual(self.read("note.txt"), "ancienne")
        self.assertEqual(self.read("projet/a.txt"), "ancien a")

    def test_apply_to_all_and_cancel(self):
        j, asked = self.run_ask({"projet": ("merge", True), "a.txt": ("cancel", False), "note.txt": ("skip", False)})
        self.assertEqual(j.state, "cancelled")
        self.assertEqual(self.read("projet/a.txt"), "ancien a")
        self.assertFalse([n for n in os.listdir(self.dest) if n.startswith(".")], "dossier temporaire retiré")

    def test_selection_and_smart_folder(self):
        j, asked = self.run_ask({"a.txt": ("replace", False)}, files=["projet/a.txt"])
        self.assertEqual(j.state, "done", j.error)
        self.assertEqual(asked, [], "a.txt pas encore là : rien à demander")
        self.assertEqual(self.read("a.txt"), "nouveau a")
        # « Tout extraire » en dossier intelligent : deux éléments à la racine → dossier « lot » ; déjà là → Fusionner ?
        os.makedirs(os.path.join(self.dest, "lot"))
        with open(os.path.join(self.dest, "lot", "note.txt"), "w") as f:
            f.write("vieille")
        j, asked = self.run_ask({"lot": ("merge", False), "note.txt": ("replace", False)}, subfolder="smart")
        self.assertEqual(j.state, "done", j.error)
        self.assertEqual(asked[0], ("lot", True))
        self.assertEqual(self.read("lot/note.txt"), "nouvelle note")
        self.assertTrue(os.path.isfile(os.path.join(self.dest, "lot", "projet", "b.txt")))
        self.assertNotIn("lot (2)", os.listdir(self.dest))


class OverwriteExtractTest(unittest.TestCase):
    """« Remplacer » à l'extraction : l'ancien fichier n'est retiré qu'une fois le nouveau en place (échange d'un
    coup, comme la question « Remplacer ? »), dans le dossier intelligent comme pour une sélection."""

    def setUp(self):
        import zipfile
        no_trash(self)
        self.tmp = tempfile.TemporaryDirectory()
        self.d = self.tmp.name
        self.arc = os.path.join(self.d, "lot.zip")
        with zipfile.ZipFile(self.arc, "w") as z:
            z.writestr("note.txt", "nouvelle note")
        self.final = os.path.join(self.d, "note.txt")
        for n, text in (("note.txt", "ancienne note"), ("autre.txt", "à moi")):
            with open(os.path.join(self.d, n), "w") as f:
                f.write(text)

    def tearDown(self):
        self.tmp.cleanup()

    def read(self, name):
        with open(os.path.join(self.d, name)) as f:
            return f.read()

    def extract(self, mode):
        """Les deux chemins : dossier intelligent (un seul élément à la racine) et éléments choisis."""
        if mode == "smart":
            o = archive.ExtractOptions(subfolder="smart", overwrite="overwrite")
        else:
            o = archive.ExtractOptions(dest=self.d, subfolder="never", overwrite="overwrite", files=["note.txt"])
        return Job("x", lambda j: archive.extract(j, self.arc, o)).run_sync()

    def test_overwrite_extract_never_removes_first(self):
        """Échec au moment de poser le nouveau fichier : l'ancien est resté, rien de caché n'est laissé."""
        from unittest import mock
        real_replace = os.replace

        def replace(src, dst, *a, **k):
            if dst == self.final:
                raise OSError("échec simulé à la pose")
            return real_replace(src, dst, *a, **k)

        def place(src, dst):
            raise OSError("échec simulé à la pose")
        for mode in ("smart", "selected"):
            with self.subTest(mode):
                with mock.patch("os.replace", replace), mock.patch.object(archive, "_place", place), \
                        mock.patch.object(fileops, "_exchange", place):
                    j = self.extract(mode)
                self.assertEqual(j.state, "failed")
                self.assertTrue(os.path.exists(self.final), "l'ancien fichier a été retiré avant la pose du nouveau")
                self.assertEqual(self.read("note.txt"), "ancienne note")
                self.assertEqual(self.read("autre.txt"), "à moi")
                self.assertFalse([n for n in os.listdir(self.d) if n.startswith(".odysseus")])

    def test_overwrite_extract_replaces_file(self):
        """Sans échec : le nouveau contenu est en place, ni « nom (2) » ni rien d'autre de changé."""
        for mode in ("smart", "selected"):
            with self.subTest(mode):
                with open(self.final, "w") as f:
                    f.write("ancienne note")
                j = self.extract(mode)
                self.assertEqual(j.state, "done", j.error)
                self.assertEqual(self.read("note.txt"), "nouvelle note")
                self.assertEqual(sorted(os.listdir(self.d)), ["autre.txt", "lot.zip", "note.txt"])
                self.assertEqual(self.read("autre.txt"), "à moi")
