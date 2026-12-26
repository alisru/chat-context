import sqlite3
import unittest

from ctx.mcp_server import _fetch_chat_messages


class TestGetChatSpotlightAndTail(unittest.TestCase):
    def setUp(self):
        self.con = sqlite3.connect(":memory:")
        self.con.row_factory = sqlite3.Row
        self.con.execute(
            "CREATE TABLE messages (chat_id TEXT, idx INTEGER, role TEXT, ts TEXT, text TEXT)"
        )
        rows = []
        for i in range(10):
            role = "user" if i % 2 == 0 else "assistant"
            rows.append(("c1", i, role, f"2026-12-24T00:0{i}:00Z", f"msg-{i}-{role}"))
        self.con.executemany("INSERT INTO messages VALUES (?,?,?,?,?)", rows)

    def tearDown(self):
        self.con.close()

    def test_roles_filter_single(self):
        res = _fetch_chat_messages(
            self.con, "c1", max_messages=10, offset=0, from_end=False, do_clean=False, roles=["user"]
        )
        self.assertEqual(res["total_messages"], 5)
        self.assertEqual([m["idx"] for m in res["messages"]], [0, 2, 4, 6, 8])

    def test_negative_offset_turn_minus_n(self):
        res = _fetch_chat_messages(
            self.con, "c1", max_messages=10, offset=-3, from_end=False, do_clean=False
        )
        self.assertEqual([m["idx"] for m in res["messages"]], [7, 8, 9])

    def test_negative_offset_with_roles(self):
        res = _fetch_chat_messages(
            self.con, "c1", max_messages=10, offset=-2, from_end=False, do_clean=False, roles=["user"]
        )
        self.assertEqual([m["idx"] for m in res["messages"]], [6, 8])

    def test_order_desc_from_end(self):
        res = _fetch_chat_messages(
            self.con, "c1", max_messages=3, offset=0, from_end=True, do_clean=False, order="desc"
        )
        self.assertEqual([m["idx"] for m in res["messages"]], [9, 8, 7])
        self.assertEqual(res["order"], "desc")

    def test_spotlight_positive_idx(self):
        res = _fetch_chat_messages(
            self.con, "c1", max_messages=20, offset=0, from_end=False, do_clean=False,
            spotlight_idx=5, before=2, after=1,
        )
        self.assertEqual(res["spotlight_center_idx"], 5)
        self.assertEqual([m["idx"] for m in res["messages"]], [3, 4, 5, 6])

    def test_spotlight_negative_turn_n_with_roles(self):
        res = _fetch_chat_messages(
            self.con, "c1", max_messages=20, offset=0, from_end=False, do_clean=False,
            roles=["user"], spotlight_idx=-2, before=1, after=1,
        )
        # user indices are [0, 2, 4, 6, 8]; -2 => idx 6
        self.assertEqual(res["spotlight_center_idx"], 6)
        self.assertEqual([m["idx"] for m in res["messages"]], [4, 6, 8])


if __name__ == "__main__":
    unittest.main()
