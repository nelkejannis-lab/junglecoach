"""A live threat (fed enemy / healing) jumps ahead of the remaining core items once the first item is done."""
import unittest

from jc import hud


class GD:
    items = {1: {"name": "Core A", "gold": {"total": 3000}, "tags": ["Damage"]},
             2: {"name": "Core B", "gold": {"total": 3000}, "tags": ["Damage"]},
             3: {"name": "Anti Heal", "gold": {"total": 3000}, "tags": ["Damage"]}}

    def completed_items(self):
        return self.items

    def item_name(self, i):
        return self.items[i]["name"]


def live(owned):
    return {"_t": 900, "build": {"core": [{"id": 1, "name": "Core A", "why": "core"}, {"id": 2, "name": "Core B", "why": "core"}],
                                 "situational": [{"id": 3, "name": "Anti Heal", "why": "Anti-Heal", "urgent": True}]},
            "_owned": owned}


class ItemPriorityTest(unittest.TestCase):
    def test_core_first_before_first_item(self):
        h = hud.build(live([]), GD(), 500, [])
        self.assertEqual(h["item"]["id"], 1)

    def test_urgent_after_first_item(self):
        h = hud.build(live([1]), GD(), 500, [1])
        self.assertEqual(h["item"]["id"], 3)
        self.assertTrue(h["item"]["urgent"])
        self.assertIn("Anti-Heal", h["item"]["why"])


if __name__ == "__main__":
    unittest.main()
