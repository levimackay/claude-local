import hashlib
import json
import os
import sqlite3
import tempfile
import unittest
from unittest import mock

import support
from support import nslib

sd = support.load_job("sql-drills", "sql_drills_run")


def table_hash(path):
    conn = sqlite3.connect(path)
    h = hashlib.sha256()
    for t in ("members", "products", "orders", "order_items", "autoship_subscriptions", "shipments"):
        for row in conn.execute("SELECT * FROM %s ORDER BY 1" % t):
            h.update(repr(row).encode())
    conn.close()
    return h.hexdigest()


class Guard(unittest.TestCase):
    def test_accepts(self):
        self.assertEqual(sd.check_readonly("SELECT 1;"), "SELECT 1")
        self.assertEqual(sd.check_readonly("  with a as (select 1) select * from a ;; "), "with a as (select 1) select * from a")
        sd.check_readonly("SELECT ';' AS s, 'DROP TABLE x' AS t -- insert here\n")
        sd.check_readonly("SELECT created_at, update_count FROM (SELECT 1 AS created_at, 2 AS update_count)")

    def test_rejects(self):
        for bad in [
            "", "   ", "DROP TABLE members", "DELETE FROM orders", "INSERT INTO members VALUES (1)",
            "SELECT 1; SELECT 2", "SELECT 1; DROP TABLE members", "PRAGMA table_info(members)",
            "ATTACH DATABASE 'x' AS y", "WITH x AS (SELECT 1) DELETE FROM orders",
            "UPDATE members SET status='x'", "/* hi */ DROP TABLE members", None,
        ]:
            with self.subTest(sql=bad):
                with self.assertRaises(ValueError):
                    sd.check_readonly(bad)

    def test_time_limit(self):
        conn = sqlite3.connect(":memory:")
        self.addCleanup(conn.close)
        slow ="WITH RECURSIVE r(n) AS (SELECT 1 UNION ALL SELECT n+1 FROM r) SELECT count(*) FROM r"
        with self.assertRaises(sqlite3.OperationalError):
            sd.run_select(conn, slow, limit_s=0.2)
        # the handler is cleared afterwards
        self.assertEqual(sd.run_select(conn, "SELECT 1")[1], [(1,)])

    def test_row_cap(self):
        conn = sqlite3.connect(":memory:")
        self.addCleanup(conn.close)
        sql = "WITH RECURSIVE r(n) AS (SELECT 1 UNION ALL SELECT n+1 FROM r WHERE n < 50) SELECT n FROM r"
        with self.assertRaises(ValueError):
            sd.run_select(conn, sql, max_rows=10)

    def test_readonly_connection(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "x.db")
            sd.build_db(path)
            conn = sd.open_readonly(path)
            with self.assertRaises(sqlite3.OperationalError):
                conn.execute("DELETE FROM members")
            conn.close()


class Compare(unittest.TestCase):
    def test_unordered(self):
        self.assertTrue(sd.rows_match([(1, "a"), (2, "b")], [(2, "b"), (1, "a")], False))
        self.assertFalse(sd.rows_match([(1, "a"), (2, "b")], [(2, "b"), (1, "a")], True))
        self.assertTrue(sd.rows_match([(1, "a"), (2, "b")], [(1, "a"), (2, "b")], True))

    def test_floats_and_ints(self):
        self.assertTrue(sd.rows_match([(1.004,)], [(1.0,)], False))
        self.assertTrue(sd.rows_match([(3,)], [(3.0,)], True))
        self.assertTrue(sd.rows_match([(2.341,), (7,)], [(7.0,), (2.344,)], False))
        self.assertFalse(sd.rows_match([(2.34,)], [(2.36,)], False))

    def test_nulls_and_mixed_types(self):
        self.assertTrue(sd.rows_match([(None, 1), ("x", 2)], [("x", 2), (None, 1)], False))

    def test_size_mismatch(self):
        self.assertFalse(sd.rows_match([(1,)], [(1,), (1,)], False))

    def test_wants_order(self):
        self.assertTrue(sd.wants_order("List the members, ordered by join date."))
        self.assertTrue(sd.wants_order("Sort results descending"))
        self.assertFalse(sd.wants_order("How many members joined in 2024?"))
        self.assertFalse(sd.wants_order("Return the border regions"))


class Seed(unittest.TestCase):
    def test_deterministic_and_shaped(self):
        with tempfile.TemporaryDirectory() as d:
            a, b = os.path.join(d, "a.db"), os.path.join(d, "b.db")
            sd.build_db(a)
            sd.build_db(b)
            self.assertEqual(table_hash(a), table_hash(b))
            ca, cb = sqlite3.connect(a), sqlite3.connect(b)
            self.addCleanup(ca.close)
            self.addCleanup(cb.close)
            counts = {}
            for t in ("members", "products", "orders", "order_items", "autoship_subscriptions", "shipments"):
                counts[t] = ca.execute("SELECT count(*) FROM %s" % t).fetchone()[0]
                self.assertEqual(counts[t], cb.execute("SELECT count(*) FROM %s" % t).fetchone()[0])
            self.assertEqual(counts["members"], 200)
            self.assertEqual(counts["products"], 40)
            self.assertEqual(counts["orders"], 1500)
            self.assertGreater(counts["order_items"], 1500)
            self.assertEqual(ca.execute("SELECT * FROM orders WHERE order_id = 1").fetchone(),
                             cb.execute("SELECT * FROM orders WHERE order_id = 1").fetchone())
            # edge cases exist
            self.assertGreater(ca.execute(
                "SELECT count(*) FROM members m WHERE NOT EXISTS (SELECT 1 FROM orders o WHERE o.member_id = m.member_id)"
            ).fetchone()[0], 0)
            self.assertGreater(ca.execute("SELECT count(*) FROM autoship_subscriptions WHERE status='cancelled'").fetchone()[0], 0)
            self.assertGreater(ca.execute(
                "SELECT count(*) FROM orders o WHERE NOT EXISTS (SELECT 1 FROM shipments s WHERE s.order_id = o.order_id)"
            ).fetchone()[0], 0)
            self.assertGreater(ca.execute("SELECT count(*) FROM members WHERE referred_by IS NOT NULL").fetchone()[0], 0)
            self.assertGreater(ca.execute("SELECT count(*) FROM orders WHERE discount_pct IS NULL").fetchone()[0], 0)
            self.assertEqual(ca.execute("SELECT count(*) FROM orders WHERE order_date < '2024-01-01'").fetchone()[0], 0)

    def test_different_seed_differs(self):
        with tempfile.TemporaryDirectory() as d:
            a, b = os.path.join(d, "a.db"), os.path.join(d, "b.db")
            sd.build_db(a, seed=42)
            sd.build_db(b, seed=7)
            self.assertNotEqual(table_hash(a), table_hash(b))


GOOD = "SELECT status, COUNT(*) AS n FROM members GROUP BY status ORDER BY status"
WRONG = "SELECT COUNT(*) FROM members WHERE status = 'active'"
BROKEN = "SELECT nope FROM missing_table"


class FakeModel:
    """One good, one wrong and one broken item; answers re-asked questions from a table."""

    def __init__(self):
        self.batch_calls = 0
        self.answer_prompts = []
        self.second = {
            "Count members by status, ordered by status, columns status and n.": GOOD,
            "How many members have status active? Return one number.": "SELECT COUNT(*) FROM members WHERE status = 'inactive'",
        }

    def __call__(self, messages, temperature=0.2, max_tokens=800, timeout=600):
        user = messages[-1]["content"]
        if "Write 5 interview-style" in user or "Write 5 interview" in user:
            self.batch_calls += 1
            items = [
                {"question": "Count members by status, ordered by status, columns status and n.",
                 "topic": "group by", "difficulty": "easy", "answer_sql": GOOD},
                {"question": "How many members have status active? Return one number.",
                 "topic": "filtering", "difficulty": "easy", "answer_sql": WRONG},
                {"question": "Select from a table that does not exist at all.",
                 "topic": "joins", "difficulty": "hard", "answer_sql": BROKEN},
                {"question": "short", "answer_sql": GOOD},
            ]
            return "Here you go:\n```json\n" + json.dumps(items) + "\n```"
        self.answer_prompts.append(user)
        for q, sql in self.second.items():
            if q in user:
                return "```sql\n%s\n```" % sql
        return "```sql\nSELECT 1\n```"


class FullLoop(unittest.TestCase):
    def test_keeps_only_verified(self):
        fake = FakeModel()
        with tempfile.TemporaryDirectory() as out, mock.patch.object(nslib, "chat", fake):
            verified, generated = sd.run_drills(out, target=5, max_batches=2)
            self.assertEqual([v["question"] for v in verified],
                             ["Count members by status, ordered by status, columns status and n."])
            self.assertEqual(generated, 8)  # 4 per batch; second batch repeats are counted then dropped
            self.assertEqual(fake.batch_calls, 2)
            # the first answer never goes into the re-ask
            for p in fake.answer_prompts:
                self.assertNotIn("GROUP BY status", p)
                self.assertNotIn(WRONG, p)
            sd.write_outputs(out, verified, generated)
            with open(os.path.join(out, "summary.txt")) as f:
                self.assertEqual(f.read().strip(), "1 verified SQL drills (8 generated, 7 dropped)")
            q = open(os.path.join(out, "questions.md")).read()
            a = open(os.path.join(out, "answers.md")).read()
            self.assertIn("CREATE TABLE members", q)
            self.assertIn("1.", q)
            self.assertNotIn("GROUP BY status", q)
            self.assertIn("GROUP BY status", a)
            self.assertIn("| status | n |", a)
            self.assertTrue(os.path.exists(os.path.join(out, "drills.db")))

    def test_stops_at_target(self):
        calls = []

        def model(messages, **kw):
            user = messages[-1]["content"]
            if "interview-style" in user:
                calls.append(1)
                n = len(calls)
                return json.dumps([{"question": "Question number %d about members by status?" % n,
                                    "topic": "t", "difficulty": "medium",
                                    "answer_sql": "SELECT status, COUNT(*) FROM members GROUP BY status"}])
            return "SELECT status, COUNT(*) FROM members GROUP BY status"

        with tempfile.TemporaryDirectory() as out, mock.patch.object(nslib, "chat", model):
            verified, _ = sd.run_drills(out, target=2, max_batches=10)
        self.assertEqual(len(verified), 2)
        self.assertEqual(len(calls), 2)

    def test_main_smoke_and_failure(self):
        fake = FakeModel()
        with tempfile.TemporaryDirectory() as out, mock.patch.object(nslib, "chat", fake), \
                mock.patch.dict(os.environ, {"NS_OUT": out, "NS_JOB_DIR": os.path.join(support.JOBS, "sql-drills")}):
            self.assertEqual(sd.main(["--smoke"]), 0)
            self.assertEqual(fake.batch_calls, 3)
        def down(*a, **k):
            raise RuntimeError("server down")
        with tempfile.TemporaryDirectory() as out, mock.patch.object(nslib, "chat", down), \
                mock.patch.dict(os.environ, {"NS_OUT": out, "NS_JOB_DIR": os.path.join(support.JOBS, "sql-drills")}):
            self.assertEqual(sd.main(["--smoke"]), 1)
            with open(os.path.join(out, "summary.txt")) as f:
                self.assertIn("0 verified", f.read())

    def test_items_ordered_by_difficulty(self):
        items = [
            {"question": "hard one", "topic": "t", "difficulty": "hard", "sql": "SELECT 1", "cols": ["x"], "rows": [(1,)]},
            {"question": "easy one", "topic": "t", "difficulty": "easy", "sql": "SELECT 1", "cols": ["x"], "rows": [(1,)]},
        ]
        with tempfile.TemporaryDirectory() as out:
            sd.write_outputs(out, items, 2)
            q = open(os.path.join(out, "questions.md")).read()
        self.assertLess(q.index("easy one"), q.index("hard one"))
        self.assertIn("### 1.", q)


if __name__ == "__main__":
    unittest.main()
