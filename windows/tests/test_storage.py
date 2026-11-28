"""State file behaviour mirrors TitleStore / Progress from the Android app."""

import tempfile
import unittest
from pathlib import Path

from kinoki.site import Title
from kinoki.storage import MIN_RESUME_MS, RECENT_LIMIT, State

T1 = Title("First", "https://mykadri.ai/1.html", "p1", "2024", "7.0")
T2 = Title("Second", "https://mykadri.ai/2.html", "p2", "2025", "8.0")


class StateTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.path = Path(self.folder.name) / "KinoKi" / "state.json"
        self.state = State(self.path)

    def tearDown(self):
        self.folder.cleanup()

    def test_favorites_toggle_and_order(self):
        self.assertTrue(self.state.favorites_toggle(T1))
        self.assertTrue(self.state.favorites_toggle(T2))
        self.assertEqual([title.name for title in self.state.favorites_all()], ["Second", "First"])
        self.assertFalse(self.state.favorites_toggle(T1))
        self.assertEqual([title.name for title in self.state.favorites_all()], ["Second"])

    def test_recent_is_capped_and_reordered(self):
        for index in range(RECENT_LIMIT + 3):
            self.state.recent_add_first(Title(str(index), f"https://mykadri.ai/{index}"))
        recent = self.state.recent_all()
        self.assertEqual(len(recent), RECENT_LIMIT)
        self.assertEqual(recent[0].name, str(RECENT_LIMIT + 2))
        self.assertEqual(recent[-1].name, "3")

    def test_state_survives_reload(self):
        self.state.favorites_toggle(T1)
        reloaded = State(self.path)
        self.assertTrue(reloaded.favorites_contains(T1.url))

    def test_progress_ignores_short_positions_and_finished_streams(self):
        url = "https://cdn/video.m3u8?token=one"
        self.state.progress_save(url, MIN_RESUME_MS - 1, 1_000_000)
        self.assertEqual(self.state.progress_get(url), 0)
        self.state.progress_save(url, 50_000, 1_000_000)
        self.assertEqual(self.state.progress_get(url), 50_000)
        self.state.progress_save(url, 950_000, 1_000_000)
        self.assertEqual(self.state.progress_get(url), 0)

    def test_progress_key_strips_query(self):
        self.state.progress_save("https://cdn/video.m3u8?token=one", 40_000, 100_000)
        self.assertEqual(self.state.progress_get("https://cdn/video.m3u8?token=two"), 40_000)

    def test_watched_rule(self):
        key = "https://mykadri.ai/1.html"
        self.state.mark_watched_if_done(key, 890_000, 1_000_000)
        self.assertFalse(self.state.is_watched(key))
        self.state.mark_watched_if_done(key, 901_000, 1_000_000)
        self.assertTrue(self.state.is_watched(key))


if __name__ == "__main__":
    unittest.main()
