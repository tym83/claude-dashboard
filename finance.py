"""Personal finance for the panel: accounts and their balances, income and spending by
category, monthly budgets, recurring payments, purchase goals, investments and a private
company stake, kept in one SQLite file outside the repository.

The same file is a command-line tool, so the Claude session behind the question bar reads
and changes the data through it:

    python3 finance.py summary | schema | schedule | forecast
    python3 finance.py sql "SELECT ..."        # read-only
    python3 finance.py write "INSERT ..."      # copies the database first
"""
import calendar
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.request
import uuid
from datetime import date, datetime, timedelta
from pathlib import Path

HOME = Path.home()
DATA_DIR = Path(os.environ.get("CLAUDE_DASH_DATA", HOME / ".claude-dashboard"))
DB_PATH = Path(os.environ.get("CLAUDE_DASH_FINANCE_DB", DATA_DIR / "finance" / "finance.db"))
CLI = Path(__file__).resolve()
FX_URL = "https://open.er-api.com/v6/latest/USD"
QUOTE_URL = "https://query1.finance.yahoo.com/v8/finance/chart/{}?range=5d&interval=1d"
BACKUPS_KEPT = 30

# kind -> (label, group). Groups make up the net worth; debts count against it.
KINDS = {
    "cash": ("Наличные", "liquid"),
    "card": ("Карта или текущий счёт", "liquid"),
    "savings": ("Накопительный счёт", "liquid"),
    "deposit": ("Вклад", "invest"),
    "brokerage": ("Брокерский счёт", "invest"),
    "crypto": ("Криптовалюта", "invest"),
    "pension": ("Пенсионный счёт", "invest"),
    "property": ("Имущество", "other"),
    "receivable": ("Мне должны", "other"),
    "credit": ("Кредитная карта", "debt"),
    "loan": ("Кредит или заём", "debt"),
}
GROUPS = {"liquid": "Деньги на счетах", "invest": "Сбережения и инвестиции", "equity": "Доля в компании",
          "other": "Имущество и прочее", "debt": "Долги"}
HOLDING_KINDS = {"stock": "Акция", "etf": "Фонд (ETF)", "bond": "Облигация", "crypto": "Криптовалюта",
                 "fund": "ПИФ", "other": "Прочее"}
CADENCES = {"weekly": 12 / 52, "monthly": 1, "quarterly": 3, "yearly": 12, "once": 0}  # months between payments
VALUATION_METHODS = {"arr": "Выручка в год × мультипликатор", "round": "Оценка последнего раунда", "manual": "Своя оценка"}

DEFAULT_CATEGORIES = [
    # name, kind, essential
    ("Жильё", "expense", 1), ("Коммунальные и связь", "expense", 1), ("Продукты", "expense", 1),
    ("Кафе и рестораны", "expense", 0), ("Транспорт", "expense", 1), ("Здоровье", "expense", 1),
    ("Спорт", "expense", 0), ("Одежда", "expense", 0), ("Подписки", "expense", 0),
    ("Путешествия", "expense", 0), ("Подарки", "expense", 0), ("Образование", "expense", 0),
    ("Техника", "expense", 0), ("Развлечения", "expense", 0), ("Налоги", "expense", 1),
    ("Кредиты и проценты", "expense", 1), ("Прочее", "expense", 0),
    ("Зарплата и выплаты", "income", 0), ("Дивиденды и проценты", "income", 0), ("Прочие доходы", "income", 0),
]

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS accounts (
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, kind TEXT NOT NULL, currency TEXT NOT NULL,
  note TEXT DEFAULT '', archived INTEGER DEFAULT 0, sort INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS balances (
  id INTEGER PRIMARY KEY, account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
  date TEXT NOT NULL, amount REAL NOT NULL, UNIQUE(account_id, date));
CREATE TABLE IF NOT EXISTS categories (
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, kind TEXT NOT NULL DEFAULT 'expense',
  budget REAL, essential INTEGER DEFAULT 0, archived INTEGER DEFAULT 0, sort INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS transactions (
  id INTEGER PRIMARY KEY, date TEXT NOT NULL, kind TEXT NOT NULL, amount REAL NOT NULL, currency TEXT NOT NULL,
  account_id INTEGER REFERENCES accounts(id) ON DELETE SET NULL,
  to_account_id INTEGER REFERENCES accounts(id) ON DELETE SET NULL,
  category_id INTEGER REFERENCES categories(id) ON DELETE SET NULL, note TEXT DEFAULT '');
CREATE INDEX IF NOT EXISTS tx_date ON transactions(date);
CREATE TABLE IF NOT EXISTS payments (
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, kind TEXT NOT NULL DEFAULT 'expense', amount REAL NOT NULL,
  currency TEXT NOT NULL, cadence TEXT NOT NULL DEFAULT 'monthly', start TEXT NOT NULL, end TEXT,
  category_id INTEGER REFERENCES categories(id) ON DELETE SET NULL,
  account_id INTEGER REFERENCES accounts(id) ON DELETE SET NULL, note TEXT DEFAULT '', archived INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS goals (
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, amount REAL NOT NULL, currency TEXT NOT NULL, deadline TEXT,
  saved REAL DEFAULT 0, account_id INTEGER REFERENCES accounts(id) ON DELETE SET NULL,
  priority INTEGER DEFAULT 2, status TEXT DEFAULT 'active', note TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS holdings (
  id INTEGER PRIMARY KEY, account_id INTEGER REFERENCES accounts(id) ON DELETE CASCADE,
  symbol TEXT DEFAULT '', name TEXT NOT NULL, kind TEXT DEFAULT 'stock', quantity REAL NOT NULL DEFAULT 0,
  price REAL NOT NULL DEFAULT 0, currency TEXT NOT NULL, cost REAL, price_at TEXT, auto INTEGER DEFAULT 1,
  archived INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS holding_history (
  holding_id INTEGER NOT NULL REFERENCES holdings(id) ON DELETE CASCADE, date TEXT NOT NULL,
  quantity REAL NOT NULL, price REAL NOT NULL, PRIMARY KEY(holding_id, date));
CREATE TABLE IF NOT EXISTS valuations (
  id INTEGER PRIMARY KEY, company TEXT NOT NULL, date TEXT NOT NULL, method TEXT NOT NULL DEFAULT 'manual',
  share_pct REAL NOT NULL, arr REAL, multiple REAL, company_value REAL NOT NULL, discount_pct REAL DEFAULT 0,
  currency TEXT NOT NULL, note TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS fx (date TEXT NOT NULL, currency TEXT NOT NULL, per_usd REAL NOT NULL,
  manual INTEGER DEFAULT 0, PRIMARY KEY(date, currency));
CREATE TABLE IF NOT EXISTS checkins (date TEXT PRIMARY KEY, note TEXT DEFAULT '', untracked REAL);
"""

# Fields the panel may write, per table. Everything else is computed.
EDITABLE = {
    "accounts": {"name": str, "kind": str, "currency": str, "note": str, "archived": int, "sort": int},
    "categories": {"name": str, "kind": str, "budget": float, "essential": int, "archived": int, "sort": int},
    "transactions": {"date": str, "kind": str, "amount": float, "currency": str, "account_id": int,
                     "to_account_id": int, "category_id": int, "note": str},
    "payments": {"name": str, "kind": str, "amount": float, "currency": str, "cadence": str, "start": str,
                 "end": str, "category_id": int, "account_id": int, "note": str, "archived": int},
    "goals": {"name": str, "amount": float, "currency": str, "deadline": str, "saved": float, "account_id": int,
              "priority": int, "status": str, "note": str},
    "holdings": {"account_id": int, "symbol": str, "name": str, "kind": str, "quantity": float, "price": float,
                 "currency": str, "cost": float, "auto": int, "archived": int},
    "valuations": {"company": str, "date": str, "method": str, "share_pct": float, "arr": float, "multiple": float,
                   "company_value": float, "discount_pct": float, "currency": str, "note": str},
}
CHOICES = {("accounts", "kind"): KINDS, ("categories", "kind"): ("expense", "income"),
           ("transactions", "kind"): ("expense", "income", "transfer"), ("payments", "kind"): ("expense", "income"),
           ("payments", "cadence"): CADENCES, ("goals", "status"): ("active", "done", "dropped"),
           ("holdings", "kind"): HOLDING_KINDS, ("valuations", "method"): VALUATION_METHODS}


def today() -> str:
    return date.today().isoformat()


def iso(d) -> str:
    return d.isoformat() if isinstance(d, date) else str(d)[:10]


def parse(d) -> date:
    return d if isinstance(d, date) else date.fromisoformat(str(d)[:10])


def month_key(d) -> str:
    return iso(d)[:7]


def add_months(d: date, n: int, day: int | None = None) -> date:
    m = d.month - 1 + n
    y, m = d.year + m // 12, m % 12 + 1
    return date(y, m, min(day or d.day, calendar.monthrange(y, m)[1]))


def months_between(a: date, b: date) -> float:
    return (b.year - a.year) * 12 + (b.month - a.month) + (b.day - a.day) / 30.4


def last_months(n: int, ref: date | None = None):
    """The n complete months before the month of ref, oldest first, as YYYY-MM."""
    ref = ref or date.today()
    first = ref.replace(day=1)
    return [month_key(add_months(first, -i)) for i in range(n, 0, -1)]


class Store:
    def __init__(self, path: Path = DB_PATH):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        os.chmod(self.path.parent, 0o700)
        self.lock = threading.RLock()
        self.db = sqlite3.connect(self.path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys = ON")
        self.db.execute("PRAGMA journal_mode = WAL")
        with self.lock, self.db:
            self.db.executescript(SCHEMA)
            if not self.db.execute("SELECT 1 FROM categories LIMIT 1").fetchone():
                self.db.executemany("INSERT INTO categories(name, kind, essential, sort) VALUES (?,?,?,?)",
                                    [(n, k, e, i) for i, (n, k, e) in enumerate(DEFAULT_CATEGORIES)])
        os.chmod(self.path, 0o600)

    # ---------------- basics ----------------

    def rows(self, sql, args=()):
        with self.lock:
            return [dict(r) for r in self.db.execute(sql, args).fetchall()]

    def setting(self, key, default=None):
        r = self.rows("SELECT value FROM settings WHERE key=?", (key,))
        return json.loads(r[0]["value"]) if r else default

    def settings(self):
        return {"base": self.setting("base", "EUR"), "tax_pct": self.setting("tax_pct", 0),
                "cushion_months": self.setting("cushion_months", 6), "checkin_days": self.setting("checkin_days", 7)}

    def set_settings(self, values: dict):
        allowed = {"base": lambda v: str(v).upper()[:3], "tax_pct": float, "cushion_months": float, "checkin_days": int}
        with self.lock, self.db:
            for k, v in values.items():
                if k in allowed and v not in (None, ""):
                    self.db.execute("INSERT OR REPLACE INTO settings VALUES (?,?)", (k, json.dumps(allowed[k](v))))

    def backup(self, reason="daily"):
        folder = self.path.parent / "backups"
        folder.mkdir(exist_ok=True)
        stamp = datetime.now().strftime("%Y-%m-%d") if reason == "daily" else datetime.now().strftime("%Y-%m-%d-%H%M%S")
        target = folder / f"finance-{stamp}-{reason}.db"
        if target.exists():
            return target
        with self.lock:
            dst = sqlite3.connect(target)
            self.db.backup(dst)
            dst.close()
        os.chmod(target, 0o600)
        for old in sorted(folder.glob("finance-*.db"))[:-BACKUPS_KEPT]:
            old.unlink()
        return target

    def save(self, table, values: dict, rid=None):
        fields = EDITABLE.get(table)
        if not fields:
            raise ValueError("unknown table")
        clean = {}
        for k, v in values.items():
            if k not in fields:
                continue
            if v in ("", None):
                clean[k] = None
                continue
            try:
                v = fields[k](v)
            except (TypeError, ValueError):
                raise ValueError(f"неверное значение поля {k}")
            if (table, k) in CHOICES and v not in CHOICES[(table, k)]:
                raise ValueError(f"неверное значение поля {k}")
            if k == "currency":
                v = v.upper()[:3]
            if k in ("date", "start", "end", "deadline"):
                parse(v)  # raises on a bad date
            clean[k] = v
        if table == "valuations":
            self._valuation(clean, rid)
        with self.lock, self.db:
            if rid:
                if clean:
                    self.db.execute(f"UPDATE {table} SET {', '.join(f'{k}=?' for k in clean)} WHERE id=?",
                                    (*clean.values(), int(rid)))
            else:
                cur = self.db.execute(f"INSERT INTO {table}({', '.join(clean)}) VALUES ({', '.join('?' * len(clean))})",
                                      tuple(clean.values()))
                rid = cur.lastrowid
        if table == "holdings":
            self.record_holding(int(rid))
        return int(rid)

    def _valuation(self, v, rid):
        old = self.rows("SELECT * FROM valuations WHERE id=?", (int(rid),))[0] if rid else {}
        merged = {**old, **v}
        if merged.get("method") == "arr" and merged.get("arr") and merged.get("multiple"):
            v["company_value"] = merged["arr"] * merged["multiple"]
        if v.get("company_value") is None and not old:
            raise ValueError("укажите оценку компании или выручку и мультипликатор")

    def delete(self, table, rid):
        if table not in EDITABLE:
            raise ValueError("unknown table")
        with self.lock, self.db:
            self.db.execute(f"DELETE FROM {table} WHERE id=?", (int(rid),))

    def set_balance(self, account_id, amount, day=None):
        with self.lock, self.db:
            self.db.execute("INSERT INTO balances(account_id, date, amount) VALUES (?,?,?) "
                            "ON CONFLICT(account_id, date) DO UPDATE SET amount=excluded.amount",
                            (int(account_id), iso(day or today()), float(amount)))

    def record_holding(self, hid, day=None):
        with self.lock, self.db:
            self.db.execute("INSERT OR REPLACE INTO holding_history(holding_id, date, quantity, price) "
                            "SELECT id, ?, quantity, price FROM holdings WHERE id=?", (iso(day or today()), hid))

    # ---------------- currencies ----------------

    def fx_table(self):
        """currency -> [(date, per_usd), ...] sorted by date."""
        out = {}
        for r in self.rows("SELECT date, currency, per_usd FROM fx ORDER BY date"):
            out.setdefault(r["currency"], []).append((r["date"], r["per_usd"]))
        out.setdefault("USD", [("1970-01-01", 1.0)])
        return out

    def refresh_fx(self, force=False):
        if not force and self.rows("SELECT 1 FROM fx WHERE date=? AND manual=0 LIMIT 1", (today(),)):
            return False
        try:
            with urllib.request.urlopen(urllib.request.Request(FX_URL, headers={"User-Agent": "claude-dashboard"}),
                                        timeout=15) as resp:
                data = json.load(resp)
        except (OSError, ValueError):
            return False
        rates = data.get("rates") or {}
        with self.lock, self.db:
            self.db.executemany("INSERT OR IGNORE INTO fx(date, currency, per_usd, manual) VALUES (?,?,?,0)",
                                [(today(), c, float(r)) for c, r in rates.items() if r])
        return True

    def set_rate(self, currency, per_usd, day=None):
        with self.lock, self.db:
            self.db.execute("INSERT OR REPLACE INTO fx(date, currency, per_usd, manual) VALUES (?,?,?,1)",
                            (iso(day or today()), currency.upper(), float(per_usd)))

    # ---------------- prices ----------------

    def refresh_prices(self):
        """Fetch quotes for holdings with a ticker and auto pricing on. Returns (updated, failed names)."""
        done, failed = 0, []
        for h in self.rows("SELECT * FROM holdings WHERE auto=1 AND archived=0 AND symbol != ''"):
            try:
                req = urllib.request.Request(QUOTE_URL.format(urllib.request.quote(h["symbol"])),
                                             headers={"User-Agent": "Mozilla/5.0"})
                with urllib.request.urlopen(req, timeout=15) as resp:
                    meta = json.load(resp)["chart"]["result"][0]["meta"]
                price, cur = float(meta["regularMarketPrice"]), (meta.get("currency") or h["currency"]).upper()
                if cur == "GBP" and meta.get("currency") == "GBp":
                    price /= 100
            except (OSError, ValueError, KeyError, IndexError, TypeError):
                failed.append(h["name"])
                continue
            with self.lock, self.db:
                self.db.execute("UPDATE holdings SET price=?, currency=?, price_at=? WHERE id=?",
                                (price, cur, datetime.now().isoformat(timespec="minutes"), h["id"]))
            self.record_holding(h["id"])
            done += 1
        return done, failed

    # ---------------- check-in ----------------

    def checkin(self, balances: dict, prices: dict, spend: dict, note: str, day=None, book_untracked=False):
        """Weekly check-in: balances by account, holding prices, spending totals by category."""
        day = iso(day or today())
        before = self.liquid_at(day, exclude_day=True)
        since = (self.rows("SELECT max(date) d FROM checkins WHERE date < ?", (day,))[0]["d"])
        for aid, amount in balances.items():
            if amount not in ("", None):
                self.set_balance(int(aid), float(amount), day)
        for hid, p in prices.items():
            if p not in ("", None):
                with self.lock, self.db:
                    self.db.execute("UPDATE holdings SET price=?, price_at=? WHERE id=?", (float(p), day, int(hid)))
                self.record_holding(int(hid), day)
        base = self.settings()["base"]
        for cid, amount in spend.items():
            if amount not in ("", None) and float(amount):
                self.save("transactions", {"date": day, "kind": "expense", "amount": float(amount), "currency": base,
                                           "category_id": int(cid), "note": "за неделю, одной суммой"})
        after = self.liquid_at(day)
        untracked, booked = None, False
        if since:
            flow = self.recorded_liquid_flow(since, day)
            untracked = round((after - before) - flow, 2)
            if book_untracked and untracked < 0:
                other = self.rows("SELECT id FROM categories WHERE kind='expense' AND name='Прочее'")
                self.save("transactions", {"date": day, "kind": "expense", "amount": -untracked, "currency": base,
                                           "category_id": other[0]["id"] if other else None,
                                           "note": "неучтённые траты по сверке"})
                booked = True
        with self.lock, self.db:
            self.db.execute("INSERT OR REPLACE INTO checkins(date, note, untracked) VALUES (?,?,?)", (day, note, untracked))
        self.backup()
        return {"untracked": untracked, "booked": booked, "since": since}

    # ---------------- analytics ----------------

    def load(self):
        base = self.settings()["base"]
        fx = self.fx_table()

        def rate(cur, day):
            hist = fx.get(cur)
            if not hist:
                return None
            best = hist[-1][1]
            for d, r in hist:
                if d <= day:
                    best = r
                else:
                    break
            return best

        def conv(amount, cur, day=None):
            if amount is None:
                return 0.0
            if not cur or cur == base:
                return float(amount)
            day = day or today()
            a, b = rate(cur, day), rate(base, day)
            if not a or not b:
                return float(amount)  # no rate yet: count it one to one and flag it in `missing_fx`
            return float(amount) / a * b
        return base, conv, fx

    def liquid_at(self, day, exclude_day=False):
        _, conv, _ = self.load()
        op = "<" if exclude_day else "<="
        total = 0.0
        for a in self.rows("SELECT * FROM accounts WHERE archived=0"):
            if KINDS.get(a["kind"], ("", ""))[1] != "liquid":
                continue
            b = self.rows(f"SELECT amount FROM balances WHERE account_id=? AND date {op} ? ORDER BY date DESC LIMIT 1",
                          (a["id"], day))
            total += conv(b[0]["amount"], a["currency"], day) if b else 0
        return total

    def recorded_liquid_flow(self, start, end):
        """Income minus spending recorded after start up to end, as it touches liquid accounts."""
        _, conv, _ = self.load()
        group = {a["id"]: KINDS.get(a["kind"], ("", "liquid"))[1] for a in self.rows("SELECT id, kind FROM accounts")}
        flow = 0.0
        for t in self.rows("SELECT * FROM transactions WHERE date > ? AND date <= ?", (start, end)):
            v = conv(t["amount"], t["currency"], t["date"])
            src = group.get(t["account_id"], "liquid")
            if t["kind"] == "income" and src == "liquid":
                flow += v
            elif t["kind"] == "expense" and src == "liquid":
                flow -= v
            elif t["kind"] == "transfer":
                dst = group.get(t["to_account_id"], "liquid")
                flow += (v if dst == "liquid" else 0) - (v if src == "liquid" else 0)
        return flow

    def overview(self, history_weeks=104):
        s = self.settings()
        base, conv, fx = self.load()
        t = date.today()
        accounts = self.rows("SELECT * FROM accounts ORDER BY archived, sort, name")
        balances = {}
        for r in self.rows("SELECT account_id, date, amount FROM balances ORDER BY date"):
            balances.setdefault(r["account_id"], []).append((r["date"], r["amount"]))
        holdings = self.rows("SELECT * FROM holdings ORDER BY archived, name")
        hhist = {}
        for r in self.rows("SELECT * FROM holding_history ORDER BY date"):
            hhist.setdefault(r["holding_id"], []).append((r["date"], r["quantity"] * r["price"]))
        vals = self.rows("SELECT * FROM valuations ORDER BY date, id")
        missing = sorted({c for c in [a["currency"] for a in accounts] + [h["currency"] for h in holdings]
                          if c != base and c not in fx} | ({base} - set(fx)))

        def at(series, day):
            v = None
            for d, x in series or ():
                if d <= day:
                    v = x
                else:
                    break
            return v

        def equity_at(day):
            latest = {}
            for v in vals:
                if v["date"] <= day:
                    latest[v["company"]] = v
            return sum(conv(v["company_value"] * v["share_pct"] / 100 * (1 - (v["discount_pct"] or 0) / 100),
                            v["currency"], day) for v in latest.values())

        def worth_at(day):
            g = {k: 0.0 for k in GROUPS}
            for a in accounts:
                if a["archived"]:
                    continue
                grp = KINDS.get(a["kind"], ("", "other"))[1]
                bal = at(balances.get(a["id"]), day) or 0
                g[grp] += conv(bal, a["currency"], day) * (-1 if grp == "debt" else 1)
            for h in holdings:
                if h["archived"]:
                    continue
                grp = KINDS.get(next((a["kind"] for a in accounts if a["id"] == h["account_id"]), "brokerage"),
                                ("", "invest"))[1]
                g[grp if grp != "debt" else "invest"] += conv(at(hhist.get(h["id"]), day) or 0, h["currency"], day)
            g["equity"] = equity_at(day)
            g["total"] = sum(g[k] for k in GROUPS)
            return g

        # Net worth history: one point per date anything was recorded, plus today.
        start = iso(t - timedelta(weeks=history_weeks))
        days = sorted({d for s_ in balances.values() for d, _ in s_} | {d for s_ in hhist.values() for d, _ in s_}
                      | {v["date"] for v in vals} | {today()})
        days = [d for d in days if d >= start]
        history = [{"date": d, **{k: round(v, 2) for k, v in worth_at(d).items()}} for d in days]
        now_ = worth_at(today())

        # Account and holding rows with values in base currency.
        acc_rows = []
        for a in accounts:
            series = balances.get(a["id"]) or []
            bal = series[-1][1] if series else None
            hval = sum(conv(h["quantity"] * h["price"], h["currency"])
                       for h in holdings if h["account_id"] == a["id"] and not h["archived"])
            acc_rows.append({**a, "kind_label": KINDS.get(a["kind"], (a["kind"],))[0],
                             "group": KINDS.get(a["kind"], ("", "other"))[1], "balance": bal,
                             "balance_date": series[-1][0] if series else None,
                             "balance_base": conv(bal or 0, a["currency"]), "holdings_base": hval})
        hold_rows = []
        for h in holdings:
            value = h["quantity"] * h["price"]
            hold_rows.append({**h, "value": value, "value_base": conv(value, h["currency"]),
                              "gain": (value - h["cost"]) if h["cost"] else None,
                              "gain_pct": ((value / h["cost"] - 1) * 100) if h["cost"] else None,
                              "account": next((a["name"] for a in accounts if a["id"] == h["account_id"]), "")})
        companies = {}
        for v in vals:
            companies.setdefault(v["company"], []).append(v)
        equity = []
        for name, items in companies.items():
            v = items[-1]
            stake = v["company_value"] * v["share_pct"] / 100
            equity.append({"company": name, "latest": v, "stake": stake,
                           "stake_discounted": stake * (1 - (v["discount_pct"] or 0) / 100),
                           "stake_base": conv(stake * (1 - (v["discount_pct"] or 0) / 100), v["currency"]),
                           "history": [{"date": x["date"], "value": conv(x["company_value"] * x["share_pct"] / 100
                                        * (1 - (x["discount_pct"] or 0) / 100), x["currency"], x["date"])} for x in items],
                           "valuations": items})

        # Cash flow by month from transactions.
        cats = {c["id"]: c for c in self.rows("SELECT * FROM categories")}
        tx = self.rows("SELECT * FROM transactions WHERE date >= ? ORDER BY date",
                       (iso(add_months(t.replace(day=1), -12)),))
        months = last_months(12) + [month_key(t)]
        flow = {m: {"month": m, "income": 0.0, "expense": 0.0} for m in months}
        by_cat = {}
        for x in tx:
            m = month_key(x["date"])
            if m not in flow or x["kind"] == "transfer":
                continue
            v = conv(x["amount"], x["currency"], x["date"])
            flow[m][x["kind"]] += v
            if x["kind"] == "expense":
                by_cat.setdefault(x["category_id"], {}).setdefault(m, 0.0)
                by_cat[x["category_id"]][m] += v
        flow_rows = [dict(f, net=f["income"] - f["expense"]) for f in flow.values()]

        # Averages over the last three complete months that have records.
        recorded = [f for f in flow_rows[:-1] if f["income"] or f["expense"]][-3:]
        payments = self.rows("SELECT * FROM payments WHERE archived=0")
        rec_exp = sum(conv(p["amount"], p["currency"]) / CADENCES[p["cadence"]]
                      for p in payments if p["kind"] == "expense" and CADENCES.get(p["cadence"])
                      and (not p["end"] or p["end"] >= today()))
        rec_inc = sum(conv(p["amount"], p["currency"]) / CADENCES[p["cadence"]]
                      for p in payments if p["kind"] == "income" and CADENCES.get(p["cadence"])
                      and (not p["end"] or p["end"] >= today()))
        budgets = sum(c["budget"] or 0 for c in cats.values() if c["kind"] == "expense" and not c["archived"])
        if recorded:
            avg_exp = sum(f["expense"] for f in recorded) / len(recorded)
            avg_inc = sum(f["income"] for f in recorded) / len(recorded)
            avg_src = f"среднее за {len(recorded)} мес. по записанным операциям"
        else:
            avg_exp = max(budgets, rec_exp)
            avg_inc = rec_inc
            avg_src = "по бюджетам и регулярным платежам: операций за прошлые месяцы ещё нет"

        # This month by category against the budget.
        cur_m = month_key(t)
        past3 = last_months(3)
        cat_rows = []
        for cid, c in cats.items():
            if c["kind"] != "expense" or (c["archived"] and not by_cat.get(cid)):
                continue
            spent = by_cat.get(cid, {}).get(cur_m, 0.0)
            avg = sum(by_cat.get(cid, {}).get(m, 0.0) for m in past3) / 3
            if spent or c["budget"] or avg:
                cat_rows.append({"id": cid, "name": c["name"], "spent": spent, "budget": c["budget"], "avg3": avg,
                                 "essential": c["essential"]})
        uncategorized = by_cat.get(None, {}).get(cur_m, 0.0)
        if uncategorized:
            cat_rows.append({"id": None, "name": "Без категории", "spent": uncategorized, "budget": None, "avg3": 0,
                             "essential": 0})
        cat_rows.sort(key=lambda r: -max(r["spent"], r["budget"] or 0))
        days_in = calendar.monthrange(t.year, t.month)[1]

        # Payments: next 60 days and per-month load for a year.
        upcoming = [o for o in self.schedule(t, t + timedelta(days=60), conv) if o["date"] >= today()]
        year_load = {}
        for o in self.schedule(t.replace(day=1), add_months(t.replace(day=1), 12) - timedelta(days=1), conv):
            m = month_key(o["date"])
            year_load.setdefault(m, {"month": m, "expense": 0.0, "income": 0.0})
            year_load[m][o["kind"]] += o["amount_base"]

        # Goals and what they ask of each month.
        goal_rows = []
        for g in self.rows("SELECT * FROM goals ORDER BY status, priority, deadline"):
            saved = g["saved"] or 0
            if g["account_id"]:
                acc = next((a for a in acc_rows if a["id"] == g["account_id"]), None)
                saved = acc["balance"] or 0 if acc else saved
                if acc and acc["currency"] != g["currency"]:
                    saved = conv(saved, acc["currency"]) / max(conv(1, g["currency"]), 1e-9)
            remaining = max(0.0, g["amount"] - saved)
            months_left = max(1.0, months_between(t, parse(g["deadline"]))) if g["deadline"] else None
            monthly = remaining / months_left if months_left else None
            goal_rows.append({**g, "saved_now": saved, "remaining": remaining, "months_left": months_left,
                              "monthly": monthly, "monthly_base": conv(monthly, g["currency"]) if monthly else None,
                              "amount_base": conv(g["amount"], g["currency"]),
                              "progress": min(1.0, saved / g["amount"]) if g["amount"] else 0})
        active_goals = [g for g in goal_rows if g["status"] == "active"]
        goals_monthly = sum(g["monthly_base"] or 0 for g in active_goals)

        liquid = now_["liquid"]
        cushion_target = avg_exp * float(s["cushion_months"])
        cushion_gap = max(0.0, cushion_target - liquid)
        need_net = avg_exp + goals_monthly + cushion_gap / 12
        tax = float(s["tax_pct"] or 0) / 100
        need_gross = need_net / (1 - tax) if tax < 1 else need_net

        # Forecast of liquid money for a year at the average pace, with and without goal purchases.
        forecast = []
        level, with_goals = liquid, liquid
        for i in range(13):
            m = add_months(t.replace(day=1), i)
            if i:
                level += avg_inc - avg_exp
                with_goals += avg_inc - avg_exp
            spent = sum(g["amount_base"] for g in active_goals if g["deadline"] and month_key(g["deadline"]) == month_key(m))
            with_goals -= spent
            forecast.append({"month": month_key(m), "liquid": round(level, 2), "after_goals": round(with_goals, 2),
                             "goal_spend": round(spent, 2)})

        last_checkin = self.rows("SELECT * FROM checkins ORDER BY date DESC LIMIT 1")
        last_checkin = last_checkin[0] if last_checkin else None
        since = (t - parse(last_checkin["date"])).days if last_checkin else None
        inv_value = sum(h["value_base"] for h in hold_rows if not h["archived"])
        inv_cost = sum(conv(h["cost"], h["currency"]) for h in hold_rows if h["cost"] and not h["archived"])
        return {
            "base": base, "settings": s, "today": today(), "missing_fx": missing,
            "fx_date": max((h[-1][0] for c, h in fx.items() if c != "USD"), default=None),
            "net": {k: round(v, 2) for k, v in now_.items()}, "groups": GROUPS, "history": history,
            "accounts": acc_rows, "holdings": hold_rows, "equity": equity,
            "cashflow": flow_rows, "avg": {"expense": avg_exp, "income": avg_inc, "source": avg_src,
                                           "recurring_expense": rec_exp, "recurring_income": rec_inc, "budgets": budgets},
            "month": {"key": cur_m, "spent": flow[cur_m]["expense"], "income": flow[cur_m]["income"],
                      "budget": budgets, "day": t.day, "days": days_in, "categories": cat_rows},
            "upcoming": upcoming, "payments_year": list(year_load.values()),
            "goals": goal_rows, "goals_monthly": goals_monthly,
            "cushion": {"months": liquid / avg_exp if avg_exp else None, "target": cushion_target,
                        "target_months": s["cushion_months"], "gap": cushion_gap},
            "plan": {"need_net": need_net, "need_gross": need_gross, "income": avg_inc, "gap": need_net - avg_inc,
                     "expense": avg_exp, "goals": goals_monthly, "cushion": cushion_gap / 12, "tax_pct": s["tax_pct"]},
            "forecast": forecast,
            "investments": {"value": inv_value, "cost": inv_cost, "gain": inv_value - inv_cost if inv_cost else None},
            "checkin": {"last": last_checkin, "days_since": since, "due": since is None or since >= int(s["checkin_days"])},
        }

    def schedule(self, start: date, end: date, conv=None):
        """Every occurrence of the recurring payments between two dates."""
        if conv is None:
            _, conv, _ = self.load()
        out = []
        for p in self.rows("SELECT * FROM payments WHERE archived=0"):
            first = parse(p["start"])
            stop = min(end, parse(p["end"])) if p["end"] else end
            step = p["cadence"]
            n, d = 0, first
            while d <= stop and n < 2000:
                if d >= start:
                    out.append({"date": iso(d), "id": p["id"], "name": p["name"], "kind": p["kind"],
                                "amount": p["amount"], "currency": p["currency"],
                                "amount_base": conv(p["amount"], p["currency"], iso(d))})
                if step == "once":
                    break
                n += 1
                d = first + timedelta(weeks=n) if step == "weekly" else add_months(first, n * int(CADENCES[step]), first.day)
        return sorted(out, key=lambda o: o["date"])

    def lists(self):
        return {
            "accounts": self.rows("SELECT * FROM accounts ORDER BY archived, sort, name"),
            "categories": self.rows("SELECT * FROM categories ORDER BY archived, kind DESC, sort, name"),
            "payments": self.rows("SELECT * FROM payments ORDER BY archived, start"),
            "kinds": {k: {"label": v[0], "group": v[1]} for k, v in KINDS.items()},
            "holding_kinds": HOLDING_KINDS, "cadences": list(CADENCES), "methods": VALUATION_METHODS,
            "currencies": sorted({r["currency"] for r in self.rows("SELECT DISTINCT currency FROM fx")} | {"EUR", "USD"}),
        }

    def transactions(self, month=None, limit=500):
        sql = ("SELECT t.*, c.name category, a.name account, b.name to_account FROM transactions t "
               "LEFT JOIN categories c ON c.id=t.category_id LEFT JOIN accounts a ON a.id=t.account_id "
               "LEFT JOIN accounts b ON b.id=t.to_account_id")
        if month:
            return self.rows(sql + " WHERE substr(t.date,1,7)=? ORDER BY t.date DESC, t.id DESC", (month,))
        return self.rows(sql + " ORDER BY t.date DESC, t.id DESC LIMIT ?", (limit,))


# ---------------- questions to Claude ----------------

ASK_PROMPT = """Ты — помощник по личным финансам владельца, вопросы приходят из строки поиска в его панели.
Данные лежат в SQLite. Работай с ними только через команду `python3 {cli}`:
- `python3 {cli} summary` — сводка в JSON: капитал по группам, счета, средние доходы и расходы, траты месяца по категориям, цели, план заработка, прогноз, платежи; все суммы в базовой валюте {base}, если не сказано иное;
- `python3 {cli} schema` — схема таблиц;
- `python3 {cli} sql "SELECT ..."` — любой запрос на чтение;
- `python3 {cli} schedule [месяцев]` — график регулярных платежей;
- `python3 {cli} write "INSERT/UPDATE/DELETE ..."` — изменение данных; перед ним база копируется. Записывай, только когда владелец прямо просит внести, поправить или удалить данные, и после записи скажи, что изменил.
Сегодня {today}. Базовая валюта — {base}. Сумма в операции хранится положительной, вид задаёт поле kind; остатки счетов — в таблице balances, последняя дата и есть текущий остаток.

Как отвечать:
- по-русски, коротко и начиная с ответа на вопрос; потом расчёт, на котором он держится, с числами из данных;
- суммы с разделителями разрядов и валютой; не выдумывай данных — если чего-то нет в базе, скажи, что нужно внести;
- на вопрос «могу ли позволить» считай: свободные деньги сверх подушки, средний свободный денежный поток, влияние на цели и сроки; отвечай да, нет или «да, если…»;
- советов по выбору конкретных акций, фондов и других финансовых инструментов не давай;
- если вопрос просит график или ответ с ним понятнее, добавь один или несколько блоков
```chart
{{"type": "line" | "bar" | "stacked" | "donut", "title": "…", "unit": "{base}", "x": ["метки"], "series": [{{"name": "…", "data": [числа]}}]}}
```
Для donut в x — названия долей, а в series один ряд. Не больше восьми рядов; каждый ряд по длине равен x."""


class Asker:
    """Runs questions from the finance search bar through `claude -p` with access to the CLI only."""

    def __init__(self, store: Store, log_path: Path):
        self.store = store
        self.path = log_path
        self.lock = threading.Lock()
        try:
            self.items = json.loads(log_path.read_text())
        except (OSError, ValueError):
            self.items = []
        for i in self.items:
            if i.get("status") == "running":
                i["status"] = "error"
                i["answer"] = i.get("answer") or "Панель перезапустилась, пока шёл ответ. Задайте вопрос ещё раз."

    def _save(self):
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.items[-200:], ensure_ascii=False))
        os.chmod(tmp, 0o600)
        os.replace(tmp, self.path)

    def list(self):
        with self.lock:
            return list(reversed(self.items[-60:]))

    def get(self, qid):
        with self.lock:
            return next((dict(i) for i in self.items if i["id"] == qid), None)

    def remove(self, qid):
        with self.lock:
            self.items = [i for i in self.items if i["id"] != qid]
            self._save()

    def ask(self, question: str, follow: str | None = None):
        parent = self.get(follow) if follow else None
        item = {"id": uuid.uuid4().hex[:12], "q": question, "answer": "", "steps": [], "status": "running",
                "at": time.time(), "sid": parent["sid"] if parent and parent.get("sid") else str(uuid.uuid4()),
                "resume": bool(parent and parent.get("sid")), "thread": parent["thread"] if parent else None}
        item["thread"] = item["thread"] or item["id"]
        with self.lock:
            self.items.append(item)
            self._save()
        threading.Thread(target=self._run, args=(item["id"],), daemon=True).start()
        return item

    def _update(self, qid, **changes):
        with self.lock:
            for i in self.items:
                if i["id"] == qid:
                    i.update(changes)
            self._save()

    def _run(self, qid):
        item = self.get(qid)
        s = self.store.settings()
        work = self.store.path.parent / "workspace"
        work.mkdir(exist_ok=True)
        prompt = ASK_PROMPT.format(cli=CLI, base=s["base"], today=today())
        cmd = ["claude", "-p", "--output-format", "stream-json", "--verbose", "--permission-mode", "default",
               "--allowedTools", f"Bash(python3 {CLI}:*)", "WebSearch", "WebFetch",
               "--append-system-prompt", prompt]
        if os.environ.get("CLAUDE_DASH_FINANCE_MODEL"):
            cmd += ["--model", os.environ["CLAUDE_DASH_FINANCE_MODEL"]]
        cmd += ["--resume", item["sid"]] if item["resume"] else ["--session-id", item["sid"], "-n", "Финансы: вопрос"]
        cmd += ["--", item["q"]]
        env = dict(os.environ, CLAUDE_DASH_FINANCE_DB=str(self.store.path))
        steps, text, result = [], [], None
        try:
            proc = subprocess.Popen(cmd, cwd=work, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env, text=True)
            for line in proc.stdout:
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                if ev.get("type") == "assistant":
                    for block in ev.get("message", {}).get("content", []):
                        if block.get("type") == "tool_use":
                            steps.append(describe_step(block))
                            self._update(qid, steps=steps[-12:])
                        elif block.get("type") == "text" and block.get("text", "").strip():
                            text.append(block["text"])
                elif ev.get("type") == "result":
                    result = ev
            proc.wait(timeout=60)
        except (OSError, subprocess.SubprocessError) as exc:
            self._update(qid, status="error", answer=f"Не получилось запустить Claude: {exc}")
            return
        if result and not result.get("is_error"):
            self._update(qid, status="done", answer=result.get("result") or (text[-1] if text else ""),
                         cost=result.get("total_cost_usd"), took=result.get("duration_ms"))
        else:
            msg = (result or {}).get("result") or (text[-1] if text else "") or "Claude завершился, не дав ответа."
            self._update(qid, status="error", answer=msg)


def describe_step(block):
    inp = block.get("input") or {}
    if block.get("name") == "Bash":
        cmd = str(inp.get("command", ""))
        m = re.search(r"finance\.py\s+(\w+)", cmd)
        verb = {"summary": "смотрю сводку", "schema": "смотрю схему данных", "sql": "читаю данные",
                "schedule": "считаю график платежей", "write": "вношу изменения", "forecast": "считаю прогноз"}
        return verb.get(m.group(1), "работаю с данными") if m else "выполняю команду"
    if block.get("name") == "WebSearch":
        return f"ищу в интернете: {inp.get('query', '')}"[:120]
    if block.get("name") == "WebFetch":
        return "читаю страницу"
    return block.get("name", "")


# ---------------- command line ----------------

def compact_summary(store: Store):
    o = store.overview(history_weeks=26)
    r = lambda v: round(v, 2) if isinstance(v, float) else v
    return {
        "base": o["base"], "today": o["today"], "net_worth": o["net"], "groups": o["groups"],
        "accounts": [{k: r(a[k]) for k in ("id", "name", "kind_label", "currency", "balance", "balance_date",
                                           "balance_base", "holdings_base", "archived")} for a in o["accounts"]],
        "holdings": [{k: r(h[k]) for k in ("id", "account", "symbol", "name", "quantity", "price", "currency",
                                           "value_base", "cost", "gain_pct", "price_at")} for h in o["holdings"]],
        "company_stakes": [{"company": e["company"], "stake_after_discount_base": r(e["stake_base"]),
                            "latest_valuation": e["latest"]} for e in o["equity"]],
        "averages": {k: r(v) for k, v in o["avg"].items()},
        "this_month": {**{k: r(v) for k, v in o["month"].items() if k != "categories"},
                       "categories": [{k: r(v) for k, v in c.items()} for c in o["month"]["categories"]]},
        "cashflow_12m": [{k: r(v) for k, v in f.items()} for f in o["cashflow"]],
        "cushion": {k: r(v) for k, v in o["cushion"].items()},
        "earn_plan": {k: r(v) for k, v in o["plan"].items()},
        "goals": [{k: r(g[k]) for k in ("id", "name", "amount", "currency", "deadline", "saved_now", "remaining",
                                        "months_left", "monthly", "status", "priority")} for g in o["goals"]],
        "upcoming_payments_60d": o["upcoming"][:40],
        "forecast_12m": o["forecast"],
        "net_worth_history": o["history"][-30:],
        "last_checkin": o["checkin"],
        "missing_fx": o["missing_fx"],
    }


def main(argv):
    if not argv:
        print(__doc__)
        return 0
    store = Store()
    cmd, rest = argv[0], argv[1:]
    out = None
    if cmd == "summary":
        out = compact_summary(store)
    elif cmd == "schema":
        print("\n".join(r["sql"] for r in store.rows("SELECT sql FROM sqlite_master WHERE sql IS NOT NULL")))
        print("\n-- accounts.kind:", json.dumps({k: v[0] for k, v in KINDS.items()}, ensure_ascii=False))
        print("-- payments.cadence:", ", ".join(CADENCES), "; transactions.kind: expense, income, transfer")
        print("-- fx.per_usd: units of the currency per 1 USD; settings values are JSON")
        return 0
    elif cmd == "sql" and rest:
        ro = sqlite3.connect(f"file:{store.path}?mode=ro", uri=True)
        ro.row_factory = sqlite3.Row
        try:
            out = [dict(r) for r in ro.execute(rest[0]).fetchmany(2000)]
        except sqlite3.Error as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
    elif cmd == "write" and rest:
        copy = store.backup("before-write")
        try:
            with store.lock, store.db:
                before = store.db.total_changes
                if ";" in rest[0].strip().rstrip(";"):
                    store.db.executescript(rest[0])
                else:
                    store.db.execute(rest[0])
            out = {"ok": True, "changed": store.db.total_changes - before, "backup": str(copy)}
        except sqlite3.Error as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
    elif cmd == "schedule":
        months = int(rest[0]) if rest else 12
        t = date.today()
        out = store.schedule(t, add_months(t, months))
    elif cmd == "forecast":
        out = store.overview()["forecast"]
    else:
        print(__doc__)
        return 2
    print(json.dumps(out, ensure_ascii=False, indent=1, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
