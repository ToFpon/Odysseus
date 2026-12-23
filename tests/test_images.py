"""Outils image (ImageMagick) : redimensionner, pivoter, convertir ; jamais d'écrasement, jamais
d'image à moitié écrite, « remplacer l'original » sûr."""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from odysseus.backend import fileops, images  # noqa: E402
from odysseus.backend.engine import Job  # noqa: E402


def run(func):
    j = Job("test", func).run_sync()
    if j.state != "done":
        raise AssertionError(f"{j.state}: {j.error}")
    return j.result


def size(path):
    out = subprocess.run(["identify", "-format", "%w %h %m|", path], capture_output=True, text=True).stdout
    w, h, fmt = out.split("|")[0].split()
    return int(w), int(h), fmt


def frames(path):
    return subprocess.run(["identify", "-format", "%wx%h ", path], capture_output=True, text=True).stdout.split()


@unittest.skipUnless(images.tool(), "ImageMagick absent")
class MultiPageTest(unittest.TestCase):
    """Document numérisé (TIFF de plusieurs pages), WebP animé : « Remplacer l'original » ne gardait que la
    PREMIÈRE page, le reste perdu sans annulation possible."""

    def setUp(self):
        from test_destructive import _purge_trash
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d)
        self.addCleanup(_purge_trash, self.d)

    def make(self, name, *args):
        path = os.path.join(self.d, name)
        subprocess.run(["convert", *args, "-size", "60x40", "xc:red", "xc:green", "xc:blue", path], check=True)
        return path

    def go(self, path, **o):
        return run(lambda j: images.process(j, [path], images.Options(replace=True, **o)))

    def test_all_pages_kept(self):
        for name in ("scan.tif", "50%d scan.tiff", "anim.webp", "anim.gif"):
            args = [] if "scan" in name else ["-delay", "20"]
            path = os.path.join(self.d, name)
            os.rename(self.make("x" + os.path.splitext(name)[1], *args), path)
            self.go(path, rotate=90)
            copy = os.path.join(self.d, "vu" + os.path.splitext(name)[1])
            os.rename(path, copy)
            self.assertEqual(frames(copy), ["40x60"] * 3, name)
            if args:
                gif = os.path.join(self.d, "vu2.gif")
                subprocess.run(["convert", copy, gif], check=True)
                delays = subprocess.run(["identify", "-format", "%T ", gif], capture_output=True, text=True).stdout
                self.assertEqual(delays.split(), ["20"] * 3, name)

    def test_conversion_would_lose_pages(self):
        for name in ("scan.tif", "anim.webp", "anim.gif"):
            path = self.make(name)
            with open(path, "rb") as f:
                before = f.read()
            job = Job("t", lambda j: images.process(j, [path], images.Options(replace=True, fmt="png"))).run_sync()
            self.assertEqual(job.state, "failed", name)
            with open(path, "rb") as f:
                self.assertEqual(f.read(), before)
            self.assertEqual(os.listdir(self.d), [name])
            run(lambda j: images.process(j, [path], images.Options(fmt="png")))      # une copie : permis
            for n in os.listdir(self.d):
                os.remove(os.path.join(self.d, n))

    def test_animated_png(self):
        import struct
        import zlib
        path = os.path.join(self.d, "anim.png")
        subprocess.run(["convert", "-size", "4x4", "xc:red", path], check=True)
        with open(path, "rb") as f:
            data = f.read()
        body = b"acTL" + struct.pack(">II", 1, 0)
        data = data[:33] + struct.pack(">I", 8) + body + struct.pack(">I", zlib.crc32(body)) + data[33:]
        with open(path, "wb") as f:
            f.write(data)
        job = Job("t", lambda j: images.process(j, [path], images.Options(replace=True, rotate=90))).run_sync()
        self.assertEqual(job.state, "failed")
        with open(path, "rb") as f:
            self.assertEqual(f.read(), data)

    def test_several_on_broken_files(self):
        for data in (b"", b"II*\0", b"II*\0\xff\xff\xff\xff", b"MM\0*\0\0\0\x08\xff\xff",
                     b"RIFF", b"\x89PNG\r\n\x1a\n\0\0"):
            path = os.path.join(self.d, "casse.bin")
            with open(path, "wb") as f:
                f.write(data)
            self.assertFalse(images.several(path), data)


class WriteSafelySafetyTest(unittest.TestCase):
    """Annoter : l'image n'est jamais écrite sous son vrai nom (erreur à mi-chemin = original abîmé ou supprimé)."""

    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d)
        self.img = os.path.join(self.d, "photo.png")
        self.put(self.img, "original")

    def put(self, path, text):
        with open(path, "w") as f:
            f.write(text)

    def read(self, path):
        with open(path) as f:
            return f.read()

    def leftovers(self):
        return [n for n in os.listdir(self.d) if n.startswith(".odysseus")]

    def test_write_safely_failure_and_concurrent_save(self):
        """Écriture interrompue, ou image modifiée entre-temps : l'original reste, rien de caché ; avec un lien,
        la cible est remplacée et le lien reste un lien."""
        from odysseus.backend.engine import Original

        def disk_full(tmp):
            self.put(tmp, "moitié")
            raise OSError(28, "No space left on device")

        def other_program(tmp):
            self.put(tmp, "annotée")
            self.put(self.img, "sauvegarde d'un autre programme")
        for name, write, kept in (("écriture interrompue", disk_full, "original"),
                                  ("modifiée entre-temps", other_program, "sauvegarde d'un autre programme")):
            with self.subTest(name):
                self.put(self.img, "original")
                with self.assertRaises(OSError):
                    images.write_safely(self.img, write, Original.read(self.img))
                self.assertEqual(self.read(self.img), kept)
                self.assertEqual(self.leftovers(), [])
        sub = os.path.join(self.d, "vrai")
        os.makedirs(sub)
        target = os.path.join(sub, "vraie.png")
        self.put(target, "original")
        link = os.path.join(self.d, "lien.png")
        os.symlink(target, link)
        images.write_safely(link, lambda tmp: self.put(tmp, "annotée"), Original.read(link))
        self.assertTrue(os.path.islink(link))
        self.assertEqual(self.read(target), "annotée")
        self.assertEqual(os.listdir(sub), ["vraie.png"])
        self.assertEqual(self.leftovers(), [])

    def test_write_safely_new_name_never_overwritten(self):
        """Sans original (nouveau nom) : posé s'il est libre ; pris entre-temps, refusé et laissé tel quel."""
        from odysseus.backend.engine import ToolError
        new = os.path.join(self.d, "photo-annoté.png")
        images.write_safely(new, lambda tmp: self.put(tmp, "annotée"))
        self.assertEqual(self.read(new), "annotée")
        self.assertEqual(self.read(self.img), "original")
        taken = os.path.join(self.d, "pris.png")

        def appears(tmp):
            self.put(tmp, "annotée")
            self.put(taken, "apparu entre-temps")
        with self.assertRaises(ToolError) as ctx:
            images.write_safely(taken, appears)
        self.assertIn("pris.png", str(ctx.exception))
        self.assertEqual(self.read(taken), "apparu entre-temps")
        self.assertEqual(self.leftovers(), [])


@unittest.skipUnless(images.tool() and shutil.which("identify"), "ImageMagick absent")
class ImagesTest(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d)

    def tearDown(self):
        from test_destructive import _purge_trash
        _purge_trash(self.d)

    def make(self, name, w=400, h=200, extra=()):
        p = os.path.join(self.d, name)
        subprocess.run(["convert", "-size", f"{w}x{h}", "plasma:", *extra, p], check=True)
        return p

    def leftovers(self):
        return [n for n in os.listdir(self.d) if n.startswith(".odysseus")]

    def test_resize_scale_and_fit(self):
        a = self.make("a.jpg")
        res = run(lambda j: images.process(j, [a], images.Options(resize="scale", scale=50, suffix=" (petite)")))
        self.assertEqual(res.created, [os.path.join(self.d, "a (petite).jpg")])
        self.assertEqual(size(res.created[0]), (200, 100, "JPEG"))
        self.assertEqual(size(a), (400, 200, "JPEG"))            # l'original ne bouge pas
        res = run(lambda j: images.process(j, [a], images.Options(resize="fit", width=100, height=100, suffix="-m")))
        self.assertEqual(size(res.created[0])[:2], (100, 50))
        # « ne pas agrandir »
        res = run(lambda j: images.process(j, [a], images.Options(resize="fit", width=4000, height=4000, suffix="-g")))
        self.assertEqual(size(res.created[0])[:2], (400, 200))
        self.assertEqual(self.leftovers(), [])

    def test_rotate_and_convert(self):
        p = self.make("logo.png", extra=("-alpha", "set", "-channel", "A", "-evaluate", "set", "50%"))
        res = run(lambda j: images.process(j, [p], images.Options(rotate=90, fmt="jpg")))
        self.assertEqual(res.created, [os.path.join(self.d, "logo.jpg")])
        self.assertEqual(size(res.created[0]), (200, 400, "JPEG"))
        res = run(lambda j: images.process(j, [p], images.Options(fmt="webp", quality=70)))
        self.assertEqual(size(res.created[0])[2], "WEBP")

    def test_never_overwrites_and_odd_names(self):
        p = self.make("photo [1].png")
        q = self.make("a:b.png", 50, 50)
        with open(os.path.join(self.d, "photo [1].jpg"), "w") as f:
            f.write("déjà là")
        res = run(lambda j: images.process(j, [p, q], images.Options(fmt="jpg")))
        self.assertEqual(sorted(os.path.basename(c) for c in res.created), ["a:b.jpg", "photo [1] (2).jpg"])
        with open(os.path.join(self.d, "photo [1].jpg")) as f:
            self.assertEqual(f.read(), "déjà là")

    def test_cancel_before_replace_or_trash(self):
        """Annuler pendant la synchronisation doit protéger l'original, même après conversion."""
        from unittest.mock import patch

        for name, fmt, stage in (("taille", "png", "_fsync"), ("format", "jpg", "_fsync"),
                                 ("disque", "jpg", "flush_to_disk")):
            with self.subTest(name=name):
                src = self.make(name + ".png")
                dest = os.path.join(self.d, name + ".jpg")
                with open(src, "rb") as fh:
                    original = fh.read()
                options = images.Options(fmt=fmt, resize="scale", scale=25, replace=True)
                marks = []
                job = Job("test", lambda j: images.process(j, [src], options,
                                                           on_file=lambda i, ok: marks.append((i, ok))))
                module = images.keep if stage == "_fsync" else fileops
                sync = getattr(module, stage)

                def cancel_on_sync(path):
                    sync(path)
                    job.cancel()

                with patch.object(module, stage, cancel_on_sync):
                    job.run_sync()
                self.assertEqual(job.state, "cancelled")
                self.assertTrue(os.path.isfile(src))
                with open(src, "rb") as fh:
                    self.assertEqual(fh.read(), original)
                if stage == "flush_to_disk":
                    self.assertEqual(size(dest), (100, 50, "JPEG"))
                else:
                    self.assertFalse(os.path.exists(dest))
                self.assertEqual(self.leftovers(), [])
                self.assertEqual(marks, [(0, False)])

                self.assertIsInstance(job.partial, fileops.Result)
                self.assertEqual(job.partial.new_items, [dest] if stage == "flush_to_disk" else [])

    def test_cancel_batch_leaves_a_way_back(self):
        """Arrêté après la première image : elle est notée pour Ctrl+Z, avec l'original qu'elle remplace."""
        for fmt, replace in (("jpg", False), ("jpg", True), ("png", True)):
            with self.subTest(fmt=fmt, replace=replace):
                stem = f"lot-{fmt}-{replace}"
                first = self.make(stem + ".png")
                second = self.make(stem + "-suite.png")
                options = images.Options(fmt=fmt, rotate=90, replace=replace)
                job = Job("test", lambda j: images.process(j, [first, second], options,
                                                           on_file=lambda i, ok: j.cancel()))
                job.run_sync()
                self.assertEqual(job.state, "cancelled")
                self.assertEqual(size(second)[:2], (400, 200))
                out = os.path.join(self.d, stem + "." + fmt)
                self.assertEqual(size(out)[:2], (200, 400))
                self.assertIsInstance(job.partial, fileops.Result)
                self.assertEqual(job.partial.new_items, [out])
                self.assertEqual((job.partial.replaced, job.partial.thrown),
                                 (([], []) if not replace else ([first], []) if fmt == "png" else ([], [first])))

    def test_replace_fsync_error_preserves_original(self):
        """Échec du premier fsync après conversion : garder la source et poursuivre le lot."""
        import errno
        from unittest.mock import patch

        sync = os.fsync

        def fail_first(fd):
            if mocked_sync.call_count == 1:
                raise OSError(errno.EIO, os.strerror(errno.EIO))
            sync(fd)

        for fmt in ("png", "jpg"):
            with self.subTest(fmt=fmt):
                first = self.make(f"premiere-{fmt}.png")
                second = self.make(f"seconde-{fmt}.png")
                with open(first, "rb") as fh:
                    original = fh.read()
                options = images.Options(fmt=fmt, resize="scale", scale=25, replace=True)
                with patch.object(os, "fsync", side_effect=fail_first) as mocked_sync:
                    res = run(lambda j: images.process(j, [first, second], options))
                self.assertTrue(os.path.isfile(first))
                with open(first, "rb") as fh:
                    self.assertEqual(fh.read(), original)
                if fmt == "jpg":
                    self.assertFalse(os.path.exists(os.path.join(self.d, "premiere-jpg.jpg")))
                self.assertEqual(res.errors, [(first, os.strerror(errno.EIO))])
                self.assertEqual(res.created, [os.path.join(self.d, f"seconde-{fmt}.{fmt}")])
                self.assertEqual(size(res.created[0])[:2], (100, 50))
                self.assertEqual(self.leftovers(), [])

    def test_replace_concurrent_save(self):
        """Une sauvegarde ou un changement de cible pendant le traitement ne doit pas être perdu."""
        from pathlib import Path
        from unittest.mock import patch

        for name, fmt in (("réécriture", "png"), ("remplacement", "png"), ("lien", "png"),
                          ("conversion", "jpg"), ("disque", "jpg")):
            with self.subTest(name=name):
                src = Path(self.make(name + ".png"))
                other = Path(self.make(name + "-nouvelle.png", 30, 20))
                saved = other.read_bytes()
                before = src.read_bytes()
                requested = src
                if name == "lien":
                    requested = src.with_name("alias.png")
                    requested.symlink_to(src)
                following = self.make(name + "-suite.png")
                options = images.Options(fmt=fmt, resize="scale", scale=25, replace=True)
                marks = []
                late = name == "disque"
                module, stage = (fileops, "flush_to_disk") if late else (images.keep, "_fsync")
                sync = getattr(module, stage)

                def save_on_sync(path):
                    sync(path)
                    if marks:
                        return
                    if name == "lien":
                        requested.unlink()
                        requested.symlink_to(other)
                    elif name == "remplacement":
                        os.replace(other, src)
                    else:
                        src.write_bytes(saved)

                with patch.object(module, stage, save_on_sync):
                    res = run(lambda j: images.process(j, [str(requested), following], options,
                                                       on_file=lambda i, ok: marks.append((i, ok))))
                self.assertTrue(src.exists())
                self.assertEqual(src.read_bytes(), before if name == "lien" else saved)
                self.assertEqual(requested.read_bytes(), saved)
                self.assertEqual(marks, [(0, False), (1, True)])
                self.assertEqual([p for p, _ in res.errors], [str(src)])
                self.assertEqual(res.trashed, [following] if fmt == "jpg" else [])
                dest = src.with_suffix(".jpg")
                self.assertEqual(dest.exists(), late)
                self.assertEqual(res.new_items, [str(dest)] * late + [res.created[-1]])
                self.assertEqual(size(res.created[-1])[:2], (100, 50))
                self.assertEqual(self.leftovers(), [])

    def test_replace_same_format(self):
        p = self.make("r.png")
        os.chmod(p, 0o640)
        res = run(lambda j: images.process(j, [p], images.Options(resize="scale", scale=25, replace=True,
                                                                  suffix="ignoré")))
        self.assertEqual(res.created, [p])
        self.assertEqual(size(p)[:2], (100, 50))
        self.assertEqual(os.stat(p).st_mode & 0o777, 0o640)
        self.assertEqual(sorted(os.listdir(self.d)), ["r.png"])

    def test_replace_other_format_trashes_original(self):
        p = self.make("t.png")
        res = run(lambda j: images.process(j, [p], images.Options(fmt="jpg", replace=True)))
        self.assertEqual(res.created, [os.path.join(self.d, "t.jpg")])
        self.assertEqual(res.trashed, [p])
        self.assertEqual(os.listdir(self.d), ["t.jpg"])

    def test_broken_image_does_not_stop_others(self):
        bad = os.path.join(self.d, "abîmée.jpg")
        with open(bad, "wb") as f:
            f.write(b"\xff\xd8 pas une image")
        good = self.make("bonne.png", 20, 20)
        res = run(lambda j: images.process(j, [bad, good], images.Options(fmt="jpg", replace=True)))
        self.assertEqual([os.path.basename(e[0]) for e in res.errors], ["abîmée.jpg"])
        self.assertTrue(os.path.exists(bad))                     # jamais touchée
        self.assertEqual(sorted(os.listdir(self.d)), ["abîmée.jpg", "bonne.jpg"])
        j = Job("t", lambda j: images.process(j, [bad], images.Options(fmt="png"))).run_sync()
        self.assertEqual(j.state, "failed")
        self.assertEqual(self.leftovers(), [])

    def test_output_names(self):
        o = images.Options(suffix=" (redim)")
        self.assertEqual(images.output_name("/x/a.JPG", o), "a (redim).JPG")
        self.assertEqual(images.output_name("/x/a.heic", o), "a (redim).jpg")      # HEIC non écrit : JPEG
        self.assertEqual(images.output_name("/x/a.heic", images.Options(fmt="png", replace=True)), "a.png")


if __name__ == "__main__":
    unittest.main()
