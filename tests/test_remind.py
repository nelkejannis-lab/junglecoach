import unittest

from jc import app, overlay


class RemindTests(unittest.TestCase):
    def setUp(self):
        self._rv = app.STATE.get("review")
        app.STATE["review"] = {"games": [], "other_games": [
            {"game_start": 100, "learnings": {"lessons": [{"text": "Alt", "text_en": "Old"}]}},
            {"game_start": 200, "learnings": {"lessons": [
                {"text": "Nächstes Game: höchstens 4 Tode. Vor jedem Vorstoß prüfen.", "text_en": "Next game: at most 4 deaths. Check first."},
                {"text": "Beibehalten: Farm-Tempo halten", "text_en": "Keep it up: farm pace"},
                {"text": "Dritter Punkt", "text_en": "Third"}]}}]}

    def tearDown(self):
        app.STATE["review"] = self._rv

    def test_auto_points_from_latest_game_first_sentence(self):
        self.assertEqual(app._remind_points({}, "de"), ["Höchstens 4 Tode", "Farm-Tempo halten", "Dritter Punkt"])
        self.assertEqual(app._remind_points({}, "en"), ["At most 4 deaths", "Farm pace", "Third"])

    def test_own_points_win(self):
        self.assertEqual(app._remind_points({"remind_points": ["A", "", "C"]}, "de"), ["A", "C"])

    def test_card_renders(self):
        im = overlay.render_reminder(["Eins", "Zwei ist ein deutlich längerer Punkt, der umbrechen muss", "Drei"], scale=1.0)
        self.assertGreater(im.size[1], 60)

    def test_ping_drives_reminder_even_without_sound(self):
        mem = {}
        snd = {"on": False, "every": 60}
        on = {**snd, "on": True}   # what the overlay passes when only the reminder is enabled
        overlay.sound_due(on, {"t": 100, "deaths": 0}, mem)
        self.assertEqual(overlay.sound_due(on, {"t": 170, "deaths": 0}, mem), "remind")


if __name__ == "__main__":
    unittest.main()
