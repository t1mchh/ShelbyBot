import unittest

from cogs.control import parse_import


class EventImportTests(unittest.TestCase):
    def test_multiple_times_and_days(self):
        events = parse_import("Война | 00:00 / 13:15 | пн,ср,пт,вс | 30 очков\nБанк | 21:55 | пн,ср,сб")
        self.assertEqual(len(events), 3)
        self.assertEqual(events[0][3:], ("0,2,4,6", "30 очков"))
        self.assertEqual(events, parse_import("Война | 00:00 / 13:15 | пн,ср,пт,вс | 30 очков\nБанк | 21:55 | пн,ср,сб"))

    def test_invalid_line(self):
        with self.assertRaisesRegex(ValueError, "Строка 2"):
            parse_import("Банк | 21:55\nЛаборатория | 25:00")
        with self.assertRaises(ValueError):
            parse_import("")
