"""Pure helpers from the UI module (no window is created)."""

import unittest

from kinoki.ui import format_time


class HelpersTest(unittest.TestCase):
    def test_format_time(self):
        self.assertEqual(format_time(0), "0:00")
        self.assertEqual(format_time(65_000), "1:05")
        self.assertEqual(format_time(3_661_000), "1:01:01")
        self.assertEqual(format_time(-5), "0:00")


if __name__ == "__main__":
    unittest.main()
