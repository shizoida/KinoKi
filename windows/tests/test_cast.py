"""The Windows host must answer with the exact Android CastHost JSON shape."""

import unittest

from kinoki.cast import CastHost, Device, PORT


class CastHostTest(unittest.TestCase):
    def setUp(self):
        self.host = CastHost("Test PC")
        self.device = Device("127.0.0.1", "Test PC")
        self.played = []
        self.host.playRequested.connect(self.played.append)
        self.paused = []
        self.host.pauseRequested.connect(lambda: self.paused.append(True))
        self.resumed = []
        self.host.resumeRequested.connect(lambda: self.resumed.append(True))
        self.stopped = []
        self.host.stopRequested.connect(lambda: self.stopped.append(True))
        self.seeks = []
        self.host.seekRequested.connect(self.seeks.append)

    def test_info_and_idle_status(self):
        info = self.host._handle("GET", "/info", "")
        self.assertEqual(info["app"], "kinoki")
        self.assertEqual(info["port"], PORT)
        status = self.host._handle("GET", "/status", "")
        self.assertTrue(status["idle"])
        self.assertEqual(status["positionMs"], 0)
        self.assertEqual(status["level"], 100)

    def test_play_payload_reaches_player(self):
        payload = {
            "url": "https://cdn/test.m3u8",
            "title": "ტესტი",
            "watchKey": "https://mykadri.tv/1.html",
            "positionMs": 12_000,
            "episodeUrls": ["https://cdn/e1.m3u8", "https://cdn/e2.m3u8"],
            "episodeTitles": ["1", "2"],
            "episodeIndex": 1,
        }
        import json

        response = self.host._handle("POST", "/play", json.dumps(payload))
        self.assertTrue(response["ok"])
        self.assertEqual(self.played, [payload])
        self.host.publish(payload["url"], payload["title"], payload["watchKey"], 12_000, 100_000, True)
        status = self.host._handle("GET", "/status", "")
        self.assertEqual(status["playing"], True)
        self.assertEqual(status["watchKey"], payload["watchKey"])

    def test_same_stream_seeks_instead_of_reloading(self):
        import json

        self.host.publish("https://cdn/test.m3u8", "t", "k", 1_000, 10_000, True)
        self.host._handle("POST", "/play", json.dumps({"url": "https://cdn/test.m3u8", "positionMs": 5_000}))
        self.assertEqual(self.played, [])
        self.assertEqual(self.seeks, [5_000])
        self.assertEqual(len(self.resumed), 1)

    def test_commands(self):
        import json

        for path in ("/pause", "/resume", "/stop"):
            self.assertTrue(self.host._handle("POST", path, "{}")["ok"])
        self.assertEqual(len(self.paused), 1)
        self.assertEqual(len(self.resumed), 1)
        self.assertEqual(len(self.stopped), 1)
        self.host._handle("POST", "/seek", json.dumps({"positionMs": 7_000}))
        self.assertEqual(self.seeks, [7_000])

    def test_volume_actions(self):
        import json

        self.assertEqual(self.host._handle("POST", "/volume", json.dumps({"action": "down"}))["level"], 90)
        self.assertEqual(self.host._handle("POST", "/volume", json.dumps({"action": "up"}))["level"], 100)
        muted = self.host._handle("POST", "/volume", json.dumps({"action": "mute"}))
        self.assertTrue(muted["muted"])
        self.assertEqual(self.host._handle("GET", "/volume", "")["max"], 100)

    def test_unknown_path(self):
        self.assertFalse(self.host._handle("GET", "/nope", "")["ok"])


if __name__ == "__main__":
    unittest.main()
