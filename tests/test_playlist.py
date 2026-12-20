"""Listes de lecture M3U (backend/playlist.py) : création, medley pris dans plusieurs dossiers."""

import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from odysseus.backend import playlist  # noqa: E402
from odysseus.backend.engine import Job  # noqa: E402


def run(func):
    j = Job("test", func).run_sync()
    if j.state != "done":
        raise AssertionError(f"{j.state}: {j.error}")
    return j.result


def touch(path, data=b"x"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(data)


def entries(m3u):
    with open(m3u, encoding="utf-8", errors="surrogateescape") as fh:
        return [l for l in fh.read().splitlines() if l and not l.startswith("#")]


class PlaylistTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="odysseus-m3u-")
        self.addCleanup(shutil.rmtree, self.root, True)
        self.music = os.path.join(self.root, "Musique")
        for rel in ("Album A/10 - Fin.mp3", "Album A/2 - Deux.mp3", "Album A/1 - Un.flac", "Album A/cover.jpg",
                    "Album A/CD2/1 - Bonus.ogg", "Album A/.cache.mp3",
                    "Album B/01 - Café.mp3", "Album B/02 - Été.m4a", "Album B/notes.txt"):
            touch(os.path.join(self.music, rel))
        # pas de ffprobe dans les tests : titres = noms de fichiers, durées inconnues (-1)
        real = playlist.shutil.which
        playlist.shutil.which = lambda name, *a, **k: None if name == "ffprobe" else real(name, *a, **k)
        self.addCleanup(setattr, playlist.shutil, "which", real)

    def test_folder_natural_order_relative_paths(self):
        a = os.path.join(self.music, "Album A")
        out = run(lambda j: playlist.create(j, playlist.collect([a], j), os.path.join(self.music, "A.m3u")))
        self.assertEqual(out, os.path.join(self.music, "A.m3u"))
        self.assertEqual(entries(out), ["Album A/1 - Un.flac", "Album A/2 - Deux.mp3", "Album A/10 - Fin.mp3",
                                        "Album A/CD2/1 - Bonus.ogg"])   # ordre naturel, CD2 après, ni jpg ni caché
        with open(out, encoding="utf-8") as fh:
            text = fh.read()
        self.assertTrue(text.startswith("#EXTM3U\n#EXTINF:-1,1 - Un\nAlbum A/1 - Un.flac\n"), text)

    def test_line_breaks_stay_in_one_entry(self):
        from gi.repository import Gio
        song = os.path.join(self.music, "Face A\nSuite.mp3")
        other = os.path.join(self.music, "CD\r2", "Bonus.flac")
        touch(song)
        touch(other)
        mix = os.path.join(self.music, "Mix.m3u")
        run(lambda j: playlist.create(j, [song], mix))
        simple = os.path.join(self.music, "Simple.m3u")
        touch(simple, b"Intro.mp3\r\n")
        run(lambda j: playlist.append(j, simple, [other]))
        for path, track, prefix in ((mix, song, []), (simple, other, ["Intro.mp3"])):
            with self.subTest(path=path):
                self.assertEqual(entries(path), prefix + [Gio.File.new_for_path(track).get_uri()])
                self.assertEqual(run(lambda j: playlist.append(j, path, [track])), (0, 1))

    def test_never_overwrites(self):
        b = os.path.join(self.music, "Album B")
        target = os.path.join(self.music, "B.m3u")
        touch(target, b"mien\n")
        out = run(lambda j: playlist.create(j, playlist.collect([b], j), target))
        self.assertEqual(os.path.basename(out), "B (2).m3u")
        with open(target, "rb") as fh:
            self.assertEqual(fh.read(), b"mien\n")
        self.assertEqual(entries(out), ["Album B/01 - Café.mp3", "Album B/02 - Été.m4a"])   # accents en UTF-8

    def test_medley_from_several_folders(self):
        """Un medley : liste créée avec un morceau de A, puis complétée dossier par dossier, sans doublon ;
        la liste est ailleurs que la musique (chemins relatifs avec « .. »)."""
        lists = os.path.join(self.root, "Listes")
        os.makedirs(lists)
        m = os.path.join(lists, "Medley.m3u")
        a1 = os.path.join(self.music, "Album A", "2 - Deux.mp3")
        run(lambda j: playlist.create(j, [a1], m))
        b = [os.path.join(self.music, "Album B", n) for n in ("02 - Été.m4a", "01 - Café.mp3")]
        added, already = run(lambda j: playlist.append(j, m, b + [a1]))
        self.assertEqual((added, already), (2, 1))
        self.assertEqual(entries(m), ["../Musique/Album A/2 - Deux.mp3", "../Musique/Album B/02 - Été.m4a",
                                      "../Musique/Album B/01 - Café.mp3"])      # ordre d'ajout gardé
        # les chemins relatifs mènent bien aux morceaux
        for e in entries(m):
            self.assertTrue(os.path.isfile(os.path.join(lists, e)), e)
        self.assertEqual(sorted(os.listdir(lists)), ["Medley.m3u"])            # aucun fichier caché laissé
        self.assertEqual(run(lambda j: playlist.append(j, m, b)), (0, 2))

    def test_cancel_during_temporary_write(self):
        """Annuler pendant la synchronisation du temporaire doit laisser le dossier intact."""
        from unittest.mock import patch

        tracks = [os.path.join(self.music, "Album A/1 - Un.flac")]
        original = b"#EXTM3U\r\nAlbum B/02 - test.mp3\r\n"
        sync = os.fsync

        def cancel_on_sync(fd):
            sync(fd)
            job.cancel()

        for mode in ("create", "append"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as folder:
                target = os.path.join(folder, "mix.m3u")
                if mode == "create":
                    job = Job("test", lambda j: playlist.create(j, tracks, target))
                else:
                    touch(target, original)
                    job = Job("test", lambda j: playlist.append(j, target, tracks))
                with patch.object(playlist.os, "fsync", cancel_on_sync):
                    job.run_sync()
                self.assertEqual(job.state, "cancelled")
                self.assertEqual(os.listdir(folder), [] if mode == "create" else ["mix.m3u"])
                if mode == "append":
                    with open(target, "rb") as fh:
                        self.assertEqual(fh.read(), original)

    def test_append_through_folder_symlink_stays_portable(self):
        """Une liste complétée depuis un raccourci doit fonctionner sur la clé sans ce raccourci."""
        link = os.path.join(self.root, "Favoris")
        os.symlink(self.music, link)
        first = "Album A/1 - Un.flac"
        second = "Album B/01 - Café.mp3"
        for name, header in (("Mix.m3u", b"#EXTM3U\n"), ("Simple.m3u", b"")):
            with self.subTest(name=name):
                path = os.path.join(link, name)
                touch(path, header + os.fsencode(first) + b"\n")
                tracks = [os.path.join(link, t) for t in (first, second)]
                self.assertEqual(run(lambda j: playlist.append(j, path, tracks)), (1, 1))
                copy = os.path.join(self.root, "Clé", name, "Musique")
                shutil.copytree(self.music, copy)
                copied = entries(os.path.join(copy, name))
                self.assertEqual(len(copied), 2)
                for entry in copied:
                    self.assertTrue(os.path.isfile(os.path.join(copy, entry)), entry)
                self.assertEqual(copied, [first, second])

    def test_append_in_subfolder_through_symlink(self):
        """Les listes et les albums sont dans deux branches du même raccourci."""
        link = os.path.join(self.root, "Favoris")
        os.symlink(self.music, link)
        os.symlink("Album B", os.path.join(self.music, "Sélection"))
        lists = os.path.join("Listes", "Trajets")
        song = os.path.join("Sélection", "01 - Café.mp3")
        track = os.path.join(link, song)
        for name, header in (("Mix.m3u", b"#EXTM3U\n"), ("Simple.m3u", b"Intro.mp3\n")):
            with self.subTest(name=name):
                path = os.path.join(link, lists, name)
                touch(path, header)
                self.assertEqual(run(lambda j: playlist.append(j, path, [track])), (1, 0))
                copy = os.path.join(self.root, "Clé", name, "Musique")
                shutil.copytree(self.music, copy, symlinks=True)
                entry = entries(os.path.join(copy, lists, name))[-1]
                self.assertTrue(os.path.samefile(os.path.join(copy, lists, entry), os.path.join(copy, song)))
                self.assertEqual(entry, "../../" + song)
                self.assertEqual(run(lambda j: playlist.append(j, path, [track])), (0, 1))

    def test_append_symlink(self):
        """Le raccourci et la liste doivent continuer à désigner le même medley."""
        target = os.path.join(self.music, "mix.m3u")
        link = os.path.join(self.root, "favoris.m3u")
        touch(target, b"Album A/1 - Un.flac\n")
        os.symlink("Musique/mix.m3u", link)
        tracks = [os.path.join(self.music, name) for name in ("Album A/1 - Un.flac", "Album A/10 - Fin.mp3")]

        result = run(lambda j: playlist.append(j, link, tracks))
        self.assertTrue(os.path.islink(link))
        self.assertEqual(os.readlink(link), "Musique/mix.m3u")
        self.assertEqual(result, (1, 1))
        self.assertEqual(entries(target), ["Album A/1 - Un.flac", "Album A/10 - Fin.mp3"])
        self.assertEqual(run(lambda j: playlist.append(j, link, tracks)), (0, 2))

    def test_append_concurrent_save(self):
        """Le lecteur peut enregistrer ou retirer la liste pendant la préparation de l'ajout."""
        from pathlib import Path
        from unittest.mock import patch

        tracks = [os.path.join(self.music, "Album A/1 - Un.flac")]
        saved = b"#EXTM3U\r\n#Radio\r\nhttps://example.org/flux\r\n"
        write = playlist._write
        for mode in ("rewrite", "replace", "remove"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as folder:
                target = Path(folder, "mix.m3u8")
                target.write_bytes(b"#EXTM3U\nancien.mp3\n")

                def save_during_append(tmp, text):
                    write(tmp, text)
                    if mode == "rewrite":
                        target.write_bytes(saved)
                    elif mode == "replace":
                        other = target.with_suffix(".tmp")
                        other.write_bytes(saved)
                        other.replace(target)
                    else:
                        target.unlink()

                with patch.object(playlist, "_write", save_during_append):
                    job = Job("test", lambda j: playlist.append(j, str(target), tracks)).run_sync()
                self.assertEqual(os.listdir(folder), [] if mode == "remove" else [target.name])
                if mode != "remove":
                    self.assertEqual(target.read_bytes(), saved)
                self.assertEqual(job.state, "failed")
                self.assertIn(target.name, job.error)

    def test_append_keeps_existing_lines(self):
        """Liste écrite par un autre programme (chemins absolus, URI, flux réseau, sans #EXTM3U) : gardée
        telle quelle, doublons reconnus quelle que soit leur écriture."""
        m = os.path.join(self.music, "autre.m3u")
        a1 = os.path.join(self.music, "Album A", "1 - Un.flac")
        a2 = os.path.join(self.music, "Album A", "2 - Deux.mp3")
        touch(m, (a1 + "\nfile://" + a2.replace(" ", "%20") + "\nhttp://radio.example/stream\n").encode())
        added, already = run(lambda j: playlist.append(j, m, [a1, a2, os.path.join(self.music, "Album B",
                                                                                   "01 - Café.mp3")]))
        self.assertEqual((added, already), (1, 2))
        with open(m, encoding="utf-8") as fh:
            lines = fh.read().splitlines()
        self.assertEqual(lines[:3], [a1, "file://" + a2.replace(" ", "%20"), "http://radio.example/stream"])
        self.assertEqual(lines[3:], ["Album B/01 - Café.mp3"])      # pas de #EXTINF dans une liste simple

    def test_append_first_track_after_bom(self):
        m = os.path.join(self.music, "simple.m3u")
        track = "Album B/01 - Café.mp3"
        old = ("\ufeff" + track).encode()
        touch(m, old)
        self.assertEqual(run(lambda j: playlist.append(j, m, [os.path.join(self.music, track)])), (0, 1))
        with open(m, "rb") as fh:
            self.assertEqual(fh.read(), old)

    def test_append_preserves_windows_playlist(self):
        m = os.path.join(self.music, "radio.m3u")
        old = "\ufeff#EXTM3U\r\nhttp://radio.example/stream\r\n".encode()
        touch(m, old)
        track = os.path.join(self.music, "Album B/01 - Café.mp3")
        self.assertEqual(run(lambda j: playlist.append(j, m, [track])), (1, 0))
        with open(m, "rb") as fh:
            self.assertEqual(fh.read(), old + "#EXTINF:-1,01 - Café\r\nAlbum B/01 - Café.mp3\r\n".encode())

    def test_nothing_to_add(self):
        j = Job("test", lambda j: playlist.create(j, playlist.collect([os.path.join(self.music, "Album B",
                                                                                   "notes.txt")], j),
                                                  os.path.join(self.music, "vide.m3u"))).run_sync()
        self.assertEqual(j.state, "failed")
        self.assertFalse(os.path.exists(os.path.join(self.music, "vide.m3u")))


if __name__ == "__main__":
    unittest.main()
