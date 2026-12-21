"""Colonne Durée après remplacement d'un média au même chemin."""

import os
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from odysseus.backend import media  # noqa: E402
from odysseus.backend.scanner import Rec  # noqa: E402
from odysseus.ui import views  # noqa: E402
from odysseus.ui.model import DirModel  # noqa: E402


def audio(stamp, size):
    rec = Rec("son.wav", "/album/son.wav", False)
    rec.mtime, rec.size, rec.stat_ok = stamp, size, True
    return rec


class DurationTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cache = os.path.join(tmp.name, "durations.json")
        self.pane = SimpleNamespace(model=Mock())
        self.pool = Mock()
        for change in (patch.object(views.features, "available", return_value=True),
                       patch.object(views, "pool_for", return_value=self.pool),
                       patch.object(media, "durations", media.DurationCache(self.cache))):
            change.start()
            self.addCleanup(change.stop)

    def request(self, rec):
        self.pool.reset_mock()
        views.request_duration(rec, self.pane)
        self.pool.submit.assert_called_once()
        return self.pool.submit.call_args.args

    def test_persistent_cache(self):
        with patch.object(media, "probe_duration", side_effect=[1, 3, 5]) as probe:
            for stamp, size, expected in ((10.1, 100, 1), (10.1, 200, 3), (10.2, 200, 5), (10.2, 200, 5)):
                rec = audio(stamp, size)
                _, work, done = self.request(rec)
                done(work())
                self.assertEqual(rec.get("duration"), expected)
                media.durations.flush()
                media.durations = media.DurationCache(self.cache)
            self.assertEqual(probe.call_count, 3)

    def test_late_result(self):
        rec = audio(10, 100)
        old_key, _, old = self.request(rec)
        DirModel._copy_stat(rec, audio(10, 200))
        new_key, _, current = self.request(rec)
        current(3)
        old(1)
        self.assertEqual(rec.get("duration"), 3)
        self.assertNotEqual(old_key, new_key)
        self.pane.model.value_arrived.assert_called_once_with(rec, "duration")

    def test_wait_for_stat(self):
        rec = Rec("son.wav", "/album/son.wav", False)
        views.request_duration(rec, self.pane)
        self.pool.submit.assert_not_called()
        rec.stat_ok = True
        self.request(rec)

    def test_legacy_entry(self):
        rec = audio(10, 100)
        media.durations.data[rec.path] = {"m": 10, "d": 1}
        with patch.object(media, "probe_duration", return_value=3) as probe:
            _, work, done = self.request(rec)
            done(work())
            self.assertEqual(rec.get("duration"), 3)
            probe.assert_called_once_with(rec.path)


class DurationCacheTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = os.path.join(tmp.name, "durations.json")

    def load(self, raw):
        with open(self.path, "w", encoding="utf-8") as f:
            f.write(raw)
        return media.DurationCache(self.path)

    def test_bad_root(self):
        for raw in ("[]", "null", "42", "{", "[" * 2000 + "]" * 2000):
            with self.subTest(root=raw[:10]):
                self.assertEqual(self.load(raw).data, {})

    def test_cached_no_duration(self):
        with patch.object(media, "probe_duration", return_value=None) as probe:
            cache = media.DurationCache(self.path)
            self.assertIsNone(cache.duration("muet.wav", 10, 50))
            cache.flush()
            self.assertIsNone(media.DurationCache(self.path).duration("muet.wav", 10, 50))
            probe.assert_called_once()

    def test_keep_valid_entries(self):
        import json
        import time

        valid = {"a": int(time.time()), "m": 10.1, "s": 50, "d": 3}
        entries = {"son.wav": valid, "vide": None, "ancien": dict(valid, a=0),
                   "date": dict(valid, a="hier"), "texte": dict(valid, d="3"),
                   "infini": dict(valid, d=float("inf")), "bool": dict(valid, d=True)}
        cache = self.load(json.dumps(entries))
        self.assertEqual(cache.data, {"son.wav": valid})
        with patch.object(media, "probe_duration", return_value=7) as probe:
            self.assertEqual(cache.duration("son.wav", 10.1, 50), 3)
            self.assertEqual(cache.duration("texte", 10.1, 50), 7)
            probe.assert_called_once_with("texte")
        cache.flush()
        self.assertEqual(set(media.DurationCache(self.path).data), {"son.wav", "texte"})
