"""Tests des miniatures OOXML / ODF intégrées et des entrées .thumbnailer isolées dans bwrap."""

import base64
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import textwrap
import unittest
import zipfile
import zlib
from unittest import mock

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("GdkPixbuf", "2.0")
from gi.repository import GdkPixbuf  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from odysseus.backend import fsinfo, scanner, thumbnails  # noqa: E402
from odysseus.settings import settings  # noqa: E402
from odysseus.ui import icons, preview  # noqa: E402


def _png_bytes(w: int, h: int, rgba: int = 0x3584E4FF) -> bytes:
    pb = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, True, 8, w, h)
    pb.fill(rgba)
    ok, buf = pb.save_to_bufferv("png", [], [])
    assert ok
    return bytes(buf)


def _jpeg_bytes(w: int, h: int, rgb: int = 0xE66100FF) -> bytes:
    pb = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, w, h)
    pb.fill(rgb)
    ok, buf = pb.save_to_bufferv("jpeg", ["quality"], ["85"])
    assert ok
    return bytes(buf)


def _fake_huge_header_png(w: int, h: int) -> bytes:
    """Construit un en-tête PNG valide annonçant w × h pixels sans allouer l'image."""
    ihdr_data = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    ihdr = struct.pack(">I", len(ihdr_data)) + b"IHDR" + ihdr_data + struct.pack(">I", zlib.crc32(b"IHDR" + ihdr_data))
    idat_raw = zlib.compress(b"\x00" * 32)
    idat = struct.pack(">I", len(idat_raw)) + b"IDAT" + idat_raw + struct.pack(">I", zlib.crc32(b"IDAT" + idat_raw))
    iend = struct.pack(">I", 0) + b"IEND" + struct.pack(">I", zlib.crc32(b"IEND"))
    return b"\x89PNG\r\n\x1a\n" + ihdr + idat + iend


class SystemThumbnailsTest(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="odysseus-sys-thumb-")
        self.cache_dir = os.path.join(self.d, "cache_thumbs")
        self.fail_dir = os.path.join(self.cache_dir, "fail", "odysseus-1.0")
        self.share_dir = os.path.join(self.d, "share")
        os.makedirs(os.path.join(self.share_dir, "thumbnailers"), exist_ok=True)
        self._p_cache = mock.patch.object(thumbnails, "CACHE", self.cache_dir)
        self._p_fail = mock.patch.object(thumbnails, "FAIL_DIR", self.fail_dir)
        self._p_cache.start()
        self._p_fail.start()
        thumbnails.reset_thumbnailers_cache()

    def tearDown(self):
        thumbnails.reset_thumbnailers_cache()
        self._p_fail.stop()
        self._p_cache.stop()
        shutil.rmtree(self.d, ignore_errors=True)

    def test_embedded_ooxml_and_odf_thumbnails_in_process_and_preview(self):
        # 1. PPTX avec docProps/thumbnail.jpeg (640x360) : extrait en mémoire sans aucun sous-processus.
        pptx = os.path.join(self.d, "slides.pptx")
        with zipfile.ZipFile(pptx, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("[Content_Types].xml", "<Types/>")
            zf.writestr("ppt/slides/slide1.xml", "<p:sld/>")
            zf.writestr("docProps/thumbnail.jpeg", _jpeg_bytes(640, 360))

        mtime = os.path.getmtime(pptx)
        ctype_pptx = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
        self.assertTrue(thumbnails.can_thumbnail(ctype_pptx, pptx))
        with mock.patch.object(subprocess, "run", side_effect=AssertionError("aucun sous-processus attendu")):
            png = thumbnails.generate(pptx, ctype_pptx, mtime, 256)
        self.assertIsNotNone(png)
        self.assertTrue(png.startswith(os.path.join(self.cache_dir, "large") + os.sep))
        pb = GdkPixbuf.Pixbuf.new_from_file(png)
        self.assertEqual(pb.get_width(), 256)
        self.assertEqual(pb.get_option("tEXt::Thumb::URI"), thumbnails.uri_for(pptx))
        self.assertEqual(pb.get_option("tEXt::Thumb::MTime"), str(int(mtime)))
        self.assertEqual(pb.get_option("tEXt::Software"), "Odysseus")
        self.assertEqual(thumbnails.lookup(pptx, mtime, 256, smaller=False), png)

        # 2. ODT avec Thumbnails/thumbnail.png + panneau d'aperçu F4 (même en partant d'un cache vide).
        odt = os.path.join(self.d, "notes.odt")
        with zipfile.ZipFile(odt, "w") as zf:
            zf.writestr("mimetype", "application/vnd.oasis.opendocument.text")
            zf.writestr("Thumbnails/thumbnail.png", _png_bytes(600, 800))
        rec = scanner.rec_for_path(odt)
        data = preview.build_preview(rec, False)
        self.assertIsNotNone(data["texture"])
        self.assertIsNotNone(thumbnails.lookup(odt, rec.mtime, 512, smaller=False))

    def test_zip_bomb_spoofed_header_and_png_pixel_flood_rejected(self):
        # 1. Bombe ZIP : flux décompressé > MAX_ZIP_THUMB_BYTES avec taille falsifiée dans le répertoire central.
        bomb = os.path.join(self.d, "bombe.odt")
        payload = b"\x89PNG\r\n\x1a\n" + (b"\x00" * (thumbnails.MAX_ZIP_THUMB_BYTES + 8192))
        with zipfile.ZipFile(bomb, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("Thumbnails/thumbnail.png", payload)
        raw = bytearray(open(bomb, "rb").read())
        orig_len = struct.pack("<I", len(payload))
        pos = raw.rfind(orig_len)
        self.assertGreaterEqual(pos, 0)
        raw[pos:pos + 4] = struct.pack("<I", 128)
        with open(bomb, "wb") as fh:
            fh.write(raw)

        with mock.patch.object(thumbnails, "_thumbnailer_dirs", return_value=[os.path.join(self.share_dir, "thumbnailers")]):
            thumbnails.reset_thumbnailers_cache()
            mtime = os.path.getmtime(bomb)
            self.assertIsNone(thumbnails.generate(bomb, "application/vnd.oasis.opendocument.text", mtime, 256))
            self.assertTrue(thumbnails.failed(bomb, mtime))

            # 2. Bombe PNG (« pixel flood » 30000 × 30000) rejetée dès size-prepared avant allocation.
            flood = os.path.join(self.d, "flood.odt")
            with zipfile.ZipFile(flood, "w") as zf:
                zf.writestr("Thumbnails/thumbnail.png", _fake_huge_header_png(30_000, 30_000))
            fmtime = os.path.getmtime(flood)
            self.assertIsNone(thumbnails.generate(flood, "application/vnd.oasis.opendocument.text", fmtime, 256))
            self.assertTrue(thumbnails.failed(flood, fmtime))

    def test_bwrap_sandboxed_thumbnailer_isolation_and_placeholders(self):
        try:
            thumbnails._ensure_bwrap_usable()
        except thumbnails._SandboxUnavailable:
            self.skipTest("bwrap non utilisable dans cet environnement")

        # Script exécuté À L'INTÉRIEUR de bwrap : vérifie lecture seule (%i), absence de ~ / self.d,
        # nettoyage de l'environnement (--clearenv), absence de réseau externe, et expansion en 1 passe.
        script = textwrap.dedent(
            f"""
            import errno, os, socket, sys
            in_path, in_uri, out_path, sz, mime, pct = sys.argv[1:7]
            assert in_path == "/tmp/input.epub", in_path
            assert in_uri == "file:///tmp/input.epub", in_uri
            assert out_path == "/tmp/output.png", out_path
            assert sz == "128", sz
            assert mime == "application/x-odysseus-test-ebook", mime
            assert pct == "100%", pct
            assert "ODYSSEUS_SECRET_ENV" not in os.environ
            assert not os.path.exists({self.d!r})
            try:
                open(in_path, "ab").close()
                raise SystemExit("l'entrée aurait dû être en lecture seule")
            except OSError as e:
                assert e.errno in (errno.EROFS, errno.EACCES), e
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                s.connect(("8.8.8.8", 53))
                raise SystemExit("le réseau aurait dû être isolé")
            except OSError:
                pass
            finally:
                s.close()
            data = open(in_path, "rb").read()
            open(out_path, "wb").write(data)
            """
        ).strip()
        b64 = base64.b64encode(script.encode("utf-8")).decode("ascii")
        entry_path = os.path.join(self.share_dir, "thumbnailers", "test-ebook.thumbnailer")
        with open(entry_path, "w", encoding="utf-8") as fh:
            fh.write(
                "[Thumbnailer Entry]\n"
                "TryExec=/usr/bin/python3\n"
                f"Exec=/usr/bin/python3 -c \"import base64; exec(base64.b64decode('{b64}'))\""
                " %i %u %o %s %m 100%%\n"
                "MimeType=application/x-odysseus-test-ebook;\n"
            )

        # Nom de fichier volontairement tordu (--flag, %o, espaces) : neutralisé par /tmp/input.epub.
        weird = os.path.join(self.d, "--evil %o 100%.epub")
        with open(weird, "wb") as fh:
            fh.write(_png_bytes(320, 240))
        mtime = os.path.getmtime(weird)

        with mock.patch.object(thumbnails, "_thumbnailer_dirs", return_value=[os.path.join(self.share_dir, "thumbnailers")]), \
                mock.patch.dict(os.environ, {"ODYSSEUS_SECRET_ENV": "ne-pas-fuir"}):
            thumbnails.reset_thumbnailers_cache()
            self.assertTrue(thumbnails.can_thumbnail("application/x-odysseus-test-ebook", weird))
            png = thumbnails.generate(weird, "application/x-odysseus-test-ebook", mtime, 128)
            self.assertIsNotNone(png)
            pb = GdkPixbuf.Pixbuf.new_from_file(png)
            self.assertEqual(pb.get_width(), 128)
            self.assertEqual(pb.get_height(), 96)

    def test_thumbnailer_timeout_and_symlink_output_rejected(self):
        try:
            thumbnails._ensure_bwrap_usable()
        except thumbnails._SandboxUnavailable:
            self.skipTest("bwrap non utilisable dans cet environnement")

        hang_entry = os.path.join(self.share_dir, "thumbnailers", "hang.thumbnailer")
        with open(hang_entry, "w", encoding="utf-8") as fh:
            fh.write(
                "[Thumbnailer Entry]\n"
                "Exec=/usr/bin/python3 -c 'import time; time.sleep(10)' %i %o\n"
                "MimeType=application/x-odysseus-hang;\n"
            )
        link_entry = os.path.join(self.share_dir, "thumbnailers", "symlink.thumbnailer")
        with open(link_entry, "w", encoding="utf-8") as fh:
            fh.write(
                "[Thumbnailer Entry]\n"
                "Exec=/usr/bin/python3 -c 'import os, sys; os.symlink(\"/usr/bin/true\", sys.argv[2])' %i %o\n"
                "MimeType=application/x-odysseus-link;\n"
            )

        f1 = os.path.join(self.d, "lent.bin")
        f2 = os.path.join(self.d, "piege.bin")
        for p in (f1, f2):
            with open(p, "wb") as fh:
                fh.write(b"data")

        with mock.patch.object(thumbnails, "_thumbnailer_dirs", return_value=[os.path.join(self.share_dir, "thumbnailers")]), \
                mock.patch.object(thumbnails, "THUMBNAILER_TIMEOUT", 0.3):
            thumbnails.reset_thumbnailers_cache()
            m1 = os.path.getmtime(f1)
            self.assertIsNone(thumbnails.generate(f1, "application/x-odysseus-hang", m1, 128))
            self.assertTrue(thumbnails.failed(f1, m1))

            m2 = os.path.getmtime(f2)
            self.assertIsNone(thumbnails.generate(f2, "application/x-odysseus-link", m2, 128))
            self.assertTrue(thumbnails.failed(f2, m2))

    def test_never_runs_on_network_mounts_symlinks_to_network_or_fifos(self):
        nas_file = "/mnt/nas/secret.odt"
        local_odt = os.path.join(self.d, "reel.odt")
        with zipfile.ZipFile(local_odt, "w") as zf:
            zf.writestr("Thumbnails/thumbnail.png", _png_bytes(200, 200))
        link_to_nas = os.path.join(self.d, "lien.odt")
        os.symlink(local_odt, link_to_nas)

        def fake_is_network(p: str) -> bool:
            return p.startswith("/mnt/nas") or os.path.abspath(p) == os.path.abspath(local_odt)

        saved_policy = settings.data.get("thumbnails", "local")
        try:
            settings.data["thumbnails"] = "always"
            with mock.patch.object(fsinfo, "is_network", side_effect=fake_is_network):
                self.assertFalse(thumbnails.can_thumbnail("application/vnd.oasis.opendocument.text", nas_file))
                rec = scanner.Rec("secret.odt", nas_file, False)
                rec.ctype = "application/vnd.oasis.opendocument.text"
                self.assertFalse(icons.thumbnails_wanted(rec))
                # Même un lien local pointant vers un chemin déclaré réseau est bloqué après realpath().
                self.assertIsNone(
                    thumbnails.generate(link_to_nas, "application/vnd.oasis.opendocument.text", 12345.0, 256)
                )
                self.assertFalse(thumbnails.failed(link_to_nas, 12345.0))
        finally:
            settings.data["thumbnails"] = saved_policy

        fifo = os.path.join(self.d, "tube.odt")
        os.mkfifo(fifo)
        self.assertIsNone(thumbnails.generate(fifo, "application/vnd.oasis.opendocument.text", 12345.0, 256))

    def test_same_second_rewrite_refreshes_thumbnail(self):
        path = os.path.join(self.d, "photo.png")
        first, second = 1700000000.25, 1700000000.75
        with open(path, "wb") as fh:
            fh.write(_png_bytes(300, 100))
        os.utime(path, (first, first))
        png = thumbnails.generate(path, "image/png", os.path.getmtime(path), 256)
        self.assertIsNotNone(png)
        self.assertEqual(thumbnails.lookup(path, first, 256), png)

        with open(path, "wb") as fh:
            fh.write(_png_bytes(100, 300))
        os.utime(path, (second, second))
        self.assertIsNone(thumbnails.lookup(path, os.path.getmtime(path), 256))
        self.assertEqual(thumbnails.generate(path, "image/png", second, 256), png)
        pb = GdkPixbuf.Pixbuf.new_from_file(thumbnails.lookup(path, second, 256))
        self.assertLess(pb.get_width(), pb.get_height())
        self.assertEqual(pb.get_option("tEXt::Thumb::MTime"), str(int(second)))

        # Une miniature freedesktop sans date fine reste partageable avec Nautilus.
        pb.savev(png, "png", ["tEXt::Thumb::MTime"], [str(int(second))])
        self.assertEqual(thumbnails.lookup(path, second, 256), png)
        self.assertIsNone(thumbnails.lookup(path, second + 1, 256))

    def test_same_second_rewrite_clears_failure(self):
        path = os.path.join(self.d, "en_cours.odt")
        first, second = 1700000000.25, 1700000000.75
        with open(path, "wb") as fh:
            fh.write(b"tronque")
        os.utime(path, (first, first))
        with mock.patch.object(thumbnails, "_external_thumbnailer", return_value=None):
            self.assertIsNone(thumbnails.generate(path, "application/vnd.oasis.opendocument.text", first, 256))
        self.assertTrue(thumbnails.failed(path, first))
        with zipfile.ZipFile(path, "w") as zf:
            zf.writestr("Thumbnails/thumbnail.png", _png_bytes(300, 200))
        os.utime(path, (second, second))
        self.assertFalse(thumbnails.failed(path, os.path.getmtime(path)))

    def test_thumbnail_link_retargeted_during_read(self):
        # Deux documents de même date : le cache ne peut pas les départager par le mtime.
        link = os.path.join(self.d, "courant.odt")
        first = os.path.join(self.d, "premier.odt")
        second = os.path.join(self.d, "second.odt")
        ctype = "application/vnd.oasis.opendocument.text"
        mtime = 1700000000
        for path, width in ((first, 300), (second, 100)):
            with zipfile.ZipFile(path, "w") as zf:
                zf.writestr("Thumbnails/thumbnail.png", _png_bytes(width, 200))
            os.utime(path, (mtime, mtime))
        os.symlink(first, link)
        os.symlink(second, link + ".new")
        read = thumbnails._office_or_system

        def switch_target(*args):
            result = read(*args)
            os.replace(link + ".new", link)
            return result

        with mock.patch.object(thumbnails, "_office_or_system", side_effect=switch_target):
            self.assertIsNone(thumbnails.generate(link, ctype, mtime, 256))
        self.assertIsNone(thumbnails.lookup(link, mtime, 256))
        self.assertFalse(thumbnails.failed(link, mtime))
        png = thumbnails.generate(link, ctype, mtime, 256)
        self.assertIsNotNone(png)
        pb = GdkPixbuf.Pixbuf.new_from_file(png)
        self.assertLess(pb.get_width(), pb.get_height())

    def test_file_changing_mid_generation_or_missing_bwrap_spares_fail_cache(self):
        # 1. Fichier en cours d'écriture : un échec transitoire ne doit pas bloquer fail/ pour la même seconde.
        changing = os.path.join(self.d, "en_cours.odt")
        with open(changing, "wb") as fh:
            fh.write(b"tronque")
        mtime = os.path.getmtime(changing)

        real_helper = thumbnails._office_or_system

        def finish_write_during_read(real_in, orig_name, ctype, px):
            res = real_helper(real_in, orig_name, ctype, px)
            with zipfile.ZipFile(changing, "w") as zf:
                zf.writestr("Thumbnails/thumbnail.png", _png_bytes(300, 300))
            return res

        with mock.patch.object(thumbnails, "_office_or_system", side_effect=finish_write_during_read):
            self.assertIsNone(thumbnails.generate(changing, "application/vnd.oasis.opendocument.text", mtime, 256))
        self.assertFalse(thumbnails.failed(changing, os.path.getmtime(changing)))
        self.assertIsNotNone(
            thumbnails.generate(changing, "application/vnd.oasis.opendocument.text", os.path.getmtime(changing), 256)
        )

        # 2. bwrap absent : aucun .thumbnailer lancé hors bac à sable, et fail/ reste vierge.
        custom = os.path.join(self.d, "livre.epub")
        with open(custom, "wb") as fh:
            fh.write(b"epub")
        entry = os.path.join(self.share_dir, "thumbnailers", "epub.thumbnailer")
        with open(entry, "w", encoding="utf-8") as fh:
            fh.write("[Thumbnailer Entry]\nExec=/usr/bin/true %i %o\nMimeType=application/epub+zip;\n")

        with mock.patch.object(thumbnails, "_thumbnailer_dirs", return_value=[os.path.join(self.share_dir, "thumbnailers")]), \
                mock.patch.object(thumbnails, "_find_bwrap", return_value=None):
            thumbnails.reset_thumbnailers_cache()
            self.assertFalse(thumbnails.can_thumbnail("application/epub+zip", custom))
            cmtime = os.path.getmtime(custom)
            self.assertIsNone(thumbnails.generate(custom, "application/epub+zip", cmtime, 256))
            self.assertFalse(thumbnails.failed(custom, cmtime))


if __name__ == "__main__":
    unittest.main()
