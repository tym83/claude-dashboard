import os
import subprocess
import sys
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import finance  # noqa: E402
from finance_demo import seed  # noqa: E402


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "f" / "finance.db"
        self.store = finance.Store(self.db)
        self.store.set_settings({"base": "EUR"})
        self.store.set_rate("EUR", 0.9)

    def tearDown(self):
        self.store.db.close()
        self.tmp.cleanup()


class EmptyDatabase(Base):
    def test_overview_without_data(self):
        o = self.store.overview()
        self.assertEqual(o["net"]["total"], 0)
        self.assertTrue(o["checkin"]["due"])
        self.assertTrue(any(c["name"] == "Продукты" for c in self.store.lists()["categories"]))

    def test_database_is_private(self):
        self.assertEqual(os.stat(self.db).st_mode & 0o777, 0o600)
        self.assertEqual(os.stat(self.db.parent).st_mode & 0o777, 0o700)


class Saving(Base):
    def test_rejects_unknown_kind_and_bad_date(self):
        with self.assertRaises(ValueError):
            self.store.save("accounts", {"name": "x", "kind": "nonsense", "currency": "EUR"})
        with self.assertRaises(ValueError):
            self.store.save("transactions", {"date": "31.12.2026", "kind": "expense", "amount": 1, "currency": "EUR"})
        with self.assertRaises(ValueError):
            self.store.save("sqlite_master", {"name": "x"})

    def test_currency_conversion(self):
        acc = self.store.save("accounts", {"name": "Dollars", "kind": "card", "currency": "usd"})
        self.store.set_balance(acc, 100)
        o = self.store.overview()
        self.assertAlmostEqual(o["net"]["liquid"], 90.0)

    def test_debt_counts_against_net_worth(self):
        a = self.store.save("accounts", {"name": "Card", "kind": "card", "currency": "EUR"})
        b = self.store.save("accounts", {"name": "Loan", "kind": "loan", "currency": "EUR"})
        self.store.set_balance(a, 1000)
        self.store.set_balance(b, 300)
        self.assertAlmostEqual(self.store.overview()["net"]["total"], 700)

    def test_valuation_from_revenue(self):
        vid = self.store.save("valuations", {"company": "Co", "date": "2026-01-01", "method": "arr", "share_pct": 10,
                                             "arr": 1000, "multiple": 4, "discount_pct": 50, "currency": "EUR"})
        v = self.store.rows("SELECT company_value FROM valuations WHERE id=?", (vid,))[0]
        self.assertEqual(v["company_value"], 4000)
        self.assertAlmostEqual(self.store.overview()["net"]["equity"], 200)


class Schedule(Base):
    def test_monthly_payment_keeps_day_and_stops_at_end(self):
        self.store.save("payments", {"name": "Loan", "kind": "expense", "amount": 100, "currency": "EUR",
                                     "cadence": "monthly", "start": "2027-01-31", "end": "2027-04-30"})
        days = [o["date"] for o in self.store.schedule(date(2027, 1, 1), date(2027, 12, 31))]
        self.assertEqual(days, ["2027-01-31", "2027-02-28", "2027-03-31", "2027-04-30"])

    def test_yearly_and_once(self):
        self.store.save("payments", {"name": "Insurance", "amount": 600, "currency": "EUR", "cadence": "yearly",
                                     "start": "2026-03-10"})
        self.store.save("payments", {"name": "Fee", "amount": 5, "currency": "EUR", "cadence": "once", "start": "2027-02-01"})
        days = [o["date"] for o in self.store.schedule(date(2027, 1, 1), date(2028, 12, 31))]
        self.assertEqual(days, ["2027-02-01", "2027-03-10", "2028-03-10"])


class Checkin(Base):
    def test_untracked_spending_is_found_and_booked(self):
        acc = self.store.save("accounts", {"name": "Card", "kind": "card", "currency": "EUR"})
        start = (date.today() - timedelta(days=7)).isoformat()
        self.store.checkin({acc: 1000}, {}, {}, "", day=start)
        food = self.store.rows("SELECT id FROM categories WHERE name='Продукты'")[0]["id"]
        r = self.store.checkin({acc: 700}, {}, {food: 100}, "", book_untracked=True)
        self.assertAlmostEqual(r["untracked"], -200)
        self.assertTrue(r["booked"])
        other = self.store.rows("SELECT amount FROM transactions WHERE note='неучтённые траты по сверке'")
        self.assertEqual(other[0]["amount"], 200)


class Demo(Base):
    def test_demo_overview_is_consistent(self):
        seed(self.store)
        o = self.store.overview()
        self.assertGreater(o["avg"]["income"], o["avg"]["expense"])
        self.assertEqual(len(o["forecast"]), 13)
        self.assertEqual(len(o["goals"]), 3)
        self.assertTrue(all(g["monthly"] > 0 for g in o["goals"]))
        self.assertAlmostEqual(o["plan"]["need_net"], o["avg"]["expense"] + o["goals_monthly"] + o["cushion"]["gap"] / 12)
        self.assertTrue(o["upcoming"])


class CommandLine(Base):
    def run_cli(self, *args):
        env = dict(os.environ, CLAUDE_DASH_FINANCE_DB=str(self.db))
        return subprocess.run([sys.executable, str(ROOT / "finance.py"), *args], capture_output=True, text=True, env=env)

    def test_sql_is_read_only(self):
        r = self.run_cli("sql", "DELETE FROM categories")
        self.assertNotEqual(r.returncode, 0)
        self.assertTrue(self.store.rows("SELECT 1 FROM categories"))

    def test_write_makes_a_backup(self):
        r = self.run_cli("write", "UPDATE categories SET budget=100 WHERE name='Продукты'")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('"changed": 1', r.stdout)
        self.assertTrue(list((self.db.parent / "backups").glob("*before-write.db")))

    def test_summary(self):
        r = self.run_cli("summary")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('"net_worth"', r.stdout)


if __name__ == "__main__":
    unittest.main()
