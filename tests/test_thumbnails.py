"""Miniatures en vol pendant le remplacement d'une image au même chemin."""

import os
import sys
import unittest
from collections import OrderedDict
from unittest.mock import Mock, patch

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from odysseus.backend.scanner import Rec  # noqa: E402
from odysseus.ui import icons  # noqa: E402
from odysseus.ui.model import DirModel  # noqa: E402


def photo(date):
    rec = Rec("photo.png", "/album/photo.png", False)
    rec.ctype = "image/png"
    rec.mtime = date
    return rec


class ThumbnailTest(unittest.TestCase):
    def setUp(self):
        # Piloter la livraison sans dépendre de la vitesse de lecture ou du fil GTK.
        self.pool = Mock()
        self.model = Mock()
        self.png = "/cache/normal/photo.png"
        for p in (patch.object(icons, "pool_for", return_value=self.pool),
                  patch.object(icons, "_textures", OrderedDict())):
            p.start()
            self.addCleanup(p.stop)

    def request(self, rec):
        icons.request_thumbnail(rec, 96, self.model)
        return self.pool.submit.call_args.args

    def test_pool_separates_revisions(self):
        key = self.request(photo(10))[0]
        self.assertEqual(key, self.request(photo(10))[0])  # deux panneaux, même version
        self.assertNotEqual(key, self.request(photo(11))[0])

    def test_old_drop_leaves_new_request_alone(self):
        rec = photo(10)
        dropped = self.request(rec)[3]
        DirModel._copy_stat(rec, photo(11))
        self.request(rec)
        dropped()
        self.assertTrue(rec.get("thumb_pending"))

    def test_old_failure_does_not_block_retry(self):
        rec = photo(10)
        done = self.request(rec)[2]
        DirModel._copy_stat(rec, photo(11))
        done(None)
        self.assertFalse(rec.get("thumb_fail"))

    def test_late_result_after_refresh(self):
        rec = photo(10)
        old_done = self.request(rec)[2]
        DirModel._copy_stat(rec, photo(11))
        new_done = self.request(rec)[2]
        latest = object()
        new_done((self.png, latest))
        old_done((self.png, object()))
        self.assertIs(icons.request_thumbnail(rec, 96, self.model), latest)
        self.model.notify_rec.assert_called_once_with(rec)

    def test_late_result_from_another_pane(self):
        old_done = self.request(photo(10))[2]
        rec = photo(11)
        latest = object()
        self.request(rec)[2]((self.png, latest))
        old_done((self.png, object()))
        self.assertIs(icons.request_thumbnail(rec, 96, self.model), latest)

    def test_reload_after_eviction_when_cache_returns_another_size(self):
        # Une seule place simule le défilement d'un album plus grand que le cache.
        for pixels, folder in ((96, "large"), (256, "normal")):
            with self.subTest(pixels=pixels, folder=folder), patch.object(icons, "TEXTURE_CACHE", 1):
                self.pool.reset_mock()
                rec = photo(10)
                png = f"/cache/{folder}/photo.png"

                def display():
                    return icons.request_thumbnail(rec, pixels, self.model)

                self.assertIsNone(display())
                first = object()
                self.pool.submit.call_args.args[2]((png, first))
                self.assertIs(display(), first)
                self.assertIs(display(), first)
                self.pool.submit.assert_called_once()  # pas de boucle sur la petite miniature

                icons._remember(("autre photo",), object())
                self.assertIsNone(display())
                self.assertIsNone(display())
                self.assertEqual(self.pool.submit.call_count, 2)  # une seule relecture
                second = object()
                self.pool.submit.call_args.args[2]((png, second))
                self.assertIs(display(), second)
                self.assertEqual(self.pool.submit.call_count, 2)

    def test_zoom_success_survives_other_size_failure(self):
        # Le zoom change avant la première réponse. Les deux tailles peuvent finir
        # dans n'importe quel ordre pour la même version de la photo.
        for failure_first in (True, False):
            with self.subTest(failure_first=failure_first):
                self.pool.reset_mock()
                rec = photo(10)
                small = self.request(rec)[2]
                icons.request_thumbnail(rec, 256, self.model)
                large = self.pool.submit.call_args.args[2]
                latest = object()
                if failure_first:
                    small(None)
                large(("/cache/large/photo.png", latest))
                if not failure_first:
                    small(None)
                self.assertIs(icons.request_thumbnail(rec, 256, self.model), latest)
                self.assertIs(icons.request_thumbnail(rec, 96, self.model), latest)
                self.assertEqual(self.pool.submit.call_count, 2)
