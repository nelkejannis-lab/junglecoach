"""Champ select automations talk to the client correctly and never touch the user's own item sets."""
import unittest

from jc import lcu


class FakeLCU(lcu.LCU):
    def __init__(self, spells=(4, 14)):
        super().__init__()
        self.calls, self.spells = [], spells

    def request(self, method, path, body=None):
        self.calls.append((method, path, body))
        if path == "/lol-summoner/v1/current-summoner":
            return {"summonerId": 7, "accountId": 9}
        if path.endswith("/sets") and method == "GET":
            return {"accountId": 9, "itemSets": [{"title": "Mein Set"}, {"title": "Moosi · Vi"}]}
        if path == "/lol-champ-select/v1/session":
            return {"localPlayerCellId": 2, "myTeam": [{"cellId": 2, "spell1Id": self.spells[0], "spell2Id": self.spells[1]}]}
        return {}


class LcuAutoTest(unittest.TestCase):
    def test_item_set_keeps_own_sets_and_replaces_old_moosi_set(self):
        f = FakeLCU()
        self.assertTrue(f.set_item_set("104", "Moosi · Graves", [("Kern", [3071, 6333]), ("Leer", [])])["ok"])
        put = next(c for c in f.calls if c[0] == "PUT")
        titles = [x["title"] for x in put[2]["itemSets"]]
        self.assertEqual(titles, ["Moosi · Graves", "Mein Set"])
        self.assertEqual(put[2]["itemSets"][0]["associatedChampions"], [104])
        self.assertEqual(len(put[2]["itemSets"][0]["blocks"]), 1)

    def test_spells_keep_flash_side(self):
        f = FakeLCU(spells=(14, 4))    # Flash on F
        f.set_spells(11, 4)
        self.assertEqual(f.calls[-1][2], {"spell1Id": 11, "spell2Id": 4})
        f = FakeLCU(spells=(4, 14))    # Flash on D
        f.set_spells(11, 4)
        self.assertEqual(f.calls[-1][2], {"spell1Id": 4, "spell2Id": 11})

    def test_spells_unchanged_when_already_set(self):
        f = FakeLCU(spells=(11, 4))
        self.assertTrue(f.set_spells(11, 4).get("unchanged"))
        self.assertFalse(any(c[0] == "PATCH" for c in f.calls))


if __name__ == "__main__":
    unittest.main()
