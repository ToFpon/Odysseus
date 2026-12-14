"""Tests des outils PDF (nécessitent qpdf, Ghostscript et python3-cairo)."""
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from odysseus.backend import pdf  # noqa: E402
from odysseus.backend.engine import Job  # noqa: E402

try:
    import cairo
except ImportError:  # pragma: no cover
    cairo = None


def run(func):
    j = Job("test", func).run_sync()
    if j.state != "done":
        raise AssertionError(f"{j.state}: {j.error}\n{j.log}")
    return j.result


class PdfCancelTest(unittest.TestCase):
    def test_cancel_before_placing_pdf(self):
        # Simuler la fin du calcul sans exiger qpdf ni pypdf.
        def produce(job, argv):
            Path(argv[-1]).write_bytes(b"resultat")
            job.cancel()

        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.object(pdf, "page_count", return_value=3), \
                mock.patch.object(pdf, "qpdf", return_value="qpdf"), \
                mock.patch.object(pdf, "_run", side_effect=produce):
            src = Path(folder, "original.pdf")
            link = Path(folder, "lien.pdf")
            link.symlink_to(src)
            for dst in (src, link, Path(folder, "copie.pdf")):
                with self.subTest(dst=dst.name):
                    src.write_bytes(b"original")
                    job = Job("test", lambda j: pdf.delete_pages(j, str(link), "2", str(dst))).run_sync()
                    self.assertEqual(job.state, "cancelled")
                    self.assertEqual(src.read_bytes(), b"original")
                    self.assertTrue(link.is_symlink())
                    self.assertEqual(set(Path(folder).iterdir()), {src, link})


@unittest.skipUnless(cairo and shutil.which("qpdf") and shutil.which("gs"), "qpdf, gs et cairo requis")
class PdfTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = self.tmp.name
        self.a = self.make("a.pdf", 3)
        self.b = self.make("b.pdf", 4, landscape=True)

    def tearDown(self):
        self.tmp.cleanup()

    def make(self, name, n, landscape=False):
        p = os.path.join(self.d, name)
        s = cairo.PDFSurface(p, 842 if landscape else 595, 595 if landscape else 842)
        c = cairo.Context(s)
        for i in range(n):
            c.move_to(50, 100)
            c.show_text(f"{name} {i + 1}")
            c.show_page()
        s.finish()
        return p

    def test_ranges(self):
        self.assertEqual(pdf.parse_ranges("", 3), [0, 1, 2])
        self.assertEqual(pdf.parse_ranges("1-3, 5, 7-", 8), [0, 1, 2, 4, 6, 7])
        self.assertEqual(pdf.parse_ranges("3-1", 3), [2, 1, 0])
        self.assertEqual(pdf.parse_ranges("z", 4), [3])
        with self.assertRaises(ValueError):
            pdf.parse_ranges("9", 3)
        self.assertEqual(pdf.to_qpdf_ranges([0, 1, 2, 4, 6, 7]), "1-3,5,7-8")

    def test_merge_pages_rotate_split(self):
        out = os.path.join(self.d, "m.pdf")
        run(lambda j: pdf.merge(j, [(self.a, ""), (self.b, "2-3")], out))
        self.assertEqual(pdf.page_count(out), 5)
        run(lambda j: pdf.delete_pages(j, out, "1", os.path.join(self.d, "d.pdf")))
        self.assertEqual(pdf.page_count(os.path.join(self.d, "d.pdf")), 4)
        run(lambda j: pdf.extract_pages(j, out, "2,4", os.path.join(self.d, "e.pdf")))
        self.assertEqual(pdf.page_count(os.path.join(self.d, "e.pdf")), 2)
        run(lambda j: pdf.rotate_pages(j, self.a, "2", 90, os.path.join(self.d, "r.pdf")))
        files = run(lambda j: pdf.split_pages(j, self.b, self.d, 3))
        self.assertEqual(len(files), 2)

    def test_split_never_overwrites(self):
        mine = os.path.join(self.d, "a-1.pdf")
        with open(mine, "w") as f:
            f.write("mon fichier")
        files = run(lambda j: pdf.split_pages(j, self.a, self.d, 1))
        self.assertEqual(open(mine).read(), "mon fichier")
        self.assertEqual([os.path.basename(f) for f in files], ["a-1 (2).pdf", "a-2.pdf", "a-3.pdf"])
        again = run(lambda j: pdf.split_pages(j, self.a, self.d, 1))
        self.assertEqual([os.path.basename(f) for f in again], ["a-1 (3).pdf", "a-2 (2).pdf", "a-3 (2).pdf"])

    def test_split_link_to_source_appears_after_name_choice(self):
        src = Path(self.a)
        original = src.read_bytes()
        link = src.with_name("a-1.pdf")

        def occupy(job):
            if job.status == link.name and not link.is_symlink():
                link.symlink_to(src.name)

        job = Job("test", lambda j: pdf.split_pages(j, self.a, self.d))
        job.subscribe(occupy)
        job.run_sync()
        self.assertTrue(link.is_symlink())
        self.assertEqual(src.read_bytes(), original)
        self.assertEqual(job.state, "done", job.error)
        self.assertEqual(Path(job.result[0]), src.with_name("a-1 (2).pdf"))
        self.assertEqual([pdf.page_count(path) for path in job.result], [1, 1, 1])

    def test_split_returns_actual_path_after_collision(self):
        other = Path(self.d, "a-1.pdf")

        def occupy(job):
            if job.status == other.name and not other.exists():
                other.write_bytes(b"autre document")

        job = Job("test", lambda j: pdf.split_pages(j, self.a, self.d))
        job.subscribe(occupy)
        job.run_sync()
        self.assertEqual(job.state, "done", job.error)
        self.assertEqual(other.read_bytes(), b"autre document")
        self.assertEqual(Path(job.result[0]), other.with_name("a-1 (2).pdf"))
        self.assertEqual(pdf.page_count(job.result[0]), 1)

    def test_output_permissions(self):
        """Fichiers produits avec les droits d'un fichier ordinaire (mkstemp crée en 0600), et un
        original modifié sur place garde les siens."""
        import stat
        from odysseus.backend.engine import UMASK
        out = os.path.join(self.d, "m.pdf")
        run(lambda j: pdf.merge(j, [(self.a, ""), (self.b, "")], out))
        self.assertEqual(stat.S_IMODE(os.stat(out).st_mode), 0o666 & ~UMASK)
        os.chmod(self.a, 0o640)
        run(lambda j: pdf.rotate_pages(j, self.a, "1", 90, self.a))
        self.assertEqual(stat.S_IMODE(os.stat(self.a).st_mode), 0o640)

    def test_watermark_and_compress(self):
        for opts in (pdf.WatermarkOptions(text="CONFIDENTIEL", position="tiled", pages="1"),
                     pdf.WatermarkOptions(text="Été €", flatten=True, dpi=72)):
            out = os.path.join(self.d, "w.pdf")
            run(lambda j: pdf.watermark(j, self.b, out, opts))
            self.assertEqual(pdf.page_count(out), 4)
        res = run(lambda j: pdf.compress(j, self.a, os.path.join(self.d, "c.pdf"), "/screen"))
        self.assertTrue(os.path.exists(res.dst))


if __name__ == "__main__":
    unittest.main()
