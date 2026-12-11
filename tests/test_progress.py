"""Durations in plain words."""
import unittest

from foxbot.progress import duration


class Steps(unittest.TestCase):
    def test_duration(self):
        self.assertEqual([duration(x) for x in (-1, 59, 61, 3661)], ["0s", "59s", "1m 01s", "1h 01m"])


if __name__ == "__main__":
    unittest.main()
