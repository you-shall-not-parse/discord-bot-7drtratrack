import unittest
from deploy.crcon_stats.clans import clan_tag, count_clans


class ClanTests(unittest.TestCase):
    def test_tags(self):
        for name in ("[7dr] Ben", "(7dr) Ben", "7DR|Ben", "7DR Ben", "<7DR>Ben"):
            self.assertEqual(clan_tag(name, "NEW"), "7DR")
        self.assertEqual(clan_tag("PTE Ben", " [rmc] "), "RMC")
        self.assertIsNone(clan_tag("Ben Smith", ""))
        self.assertIsNone(clan_tag("[123] Ben", None))

    def test_threshold_per_game_and_side(self):
        rows = ([(1, "allies", "7DR")] * 22 + [(1, "axis", "RMC")] * 30
                + [(1, "axis", "7DR")] * 15 + [(1, "allies", "RMC")] * 15
                + [(2, "axis", "7DR")] * 16 + [(2, "allies", "7DR")] * 15
                + [(2, None, "7DR")] * 16)
        result = count_clans(rows)
        self.assertEqual(result[1], {"allies": [{"tag": "7DR", "count": 22}],
                                     "axis": [{"tag": "RMC", "count": 30}]})
        self.assertEqual(result[2], {"allies": [], "axis": [{"tag": "7DR", "count": 16}]})

    def test_all_qualifying_tags(self):
        rows = [(1, "axis", tag) for tag in ("ZFG", "RMC", "7DR") for _ in range(16)]
        rows.append((1, "axis", "ZFG"))
        self.assertEqual([x["tag"] for x in count_clans(rows)[1]["axis"]], ["ZFG", "7DR", "RMC"])
