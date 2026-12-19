"""Fill a finance database with half a year of invented data for screenshots and tests.

    CLAUDE_DASH_FINANCE_DB=/tmp/demo.db python3 tests/finance_demo.py
"""
import random
import sys
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import finance  # noqa: E402


def seed(store: finance.Store, ref: date | None = None):
    rnd = random.Random(7)
    ref = ref or date.today()
    store.set_settings({"base": "EUR", "tax_pct": 15, "cushion_months": 6})
    for cur, rate in {"EUR": 0.92, "RUB": 96.0, "CZK": 23.1, "GBP": 0.79}.items():
        store.set_rate(cur, rate, ref - timedelta(days=200))
        store.set_rate(cur, rate, ref)
    acc = {}
    for name, kind, cur in [("Основная карта", "card", "EUR"), ("Наличные", "cash", "EUR"),
                            ("Накопительный счёт", "savings", "EUR"), ("Брокерский счёт", "brokerage", "USD"),
                            ("Кредитная карта", "credit", "EUR"), ("Автокредит", "loan", "EUR")]:
        acc[name] = store.save("accounts", {"name": name, "kind": kind, "currency": cur})
    cats = {c["name"]: c["id"] for c in store.rows("SELECT id, name FROM categories")}
    budgets = {"Жильё": 1400, "Продукты": 500, "Кафе и рестораны": 300, "Транспорт": 200, "Подписки": 60,
               "Спорт": 120, "Развлечения": 150, "Коммунальные и связь": 160}
    for n, b in budgets.items():
        store.save("categories", {"budget": b}, cats[n])
    start = ref.replace(day=1) - timedelta(days=170)
    d = start
    card, savings, loan = 2400.0, 6000.0, 9000.0
    while d <= ref:
        if d.day == 5:
            store.save("transactions", {"date": d.isoformat(), "kind": "income", "amount": 5200, "currency": "EUR",
                                        "account_id": acc["Основная карта"], "category_id": cats["Зарплата и выплаты"]})
            card += 5200
            store.save("transactions", {"date": d.isoformat(), "kind": "transfer", "amount": 600, "currency": "EUR",
                                        "account_id": acc["Основная карта"], "to_account_id": acc["Накопительный счёт"]})
            card -= 600
            savings += 600
        if d.day == 1:
            for n, amt in [("Жильё", 1400), ("Коммунальные и связь", 150), ("Подписки", 55)]:
                store.save("transactions", {"date": d.isoformat(), "kind": "expense", "amount": amt, "currency": "EUR",
                                            "account_id": acc["Основная карта"], "category_id": cats[n]})
                card -= amt
            loan -= 300
            card -= 340
            store.save("transactions", {"date": d.isoformat(), "kind": "expense", "amount": 340, "currency": "EUR",
                                        "account_id": acc["Основная карта"], "category_id": cats["Кредиты и проценты"]})
        if d.weekday() == 6:
            for n, lo, hi in [("Продукты", 90, 150), ("Кафе и рестораны", 30, 110), ("Транспорт", 25, 60),
                              ("Развлечения", 0, 70), ("Прочее", 0, 60)]:
                amt = round(rnd.uniform(lo, hi), 2)
                if amt:
                    store.save("transactions", {"date": d.isoformat(), "kind": "expense", "amount": amt,
                                                "currency": "EUR", "account_id": acc["Основная карта"],
                                                "category_id": cats[n]})
                    card -= amt
            card -= rnd.uniform(0, 80)  # spending nobody wrote down
            store.set_balance(acc["Основная карта"], round(card, 2), d)
            store.set_balance(acc["Накопительный счёт"], round(savings, 2), d)
            store.set_balance(acc["Наличные"], round(rnd.uniform(80, 200), 2), d)
            store.set_balance(acc["Кредитная карта"], round(rnd.uniform(100, 600), 2), d)
            store.set_balance(acc["Автокредит"], round(loan, 2), d)
            store.set_balance(acc["Брокерский счёт"], 350, d)
            store.db.execute("INSERT OR REPLACE INTO checkins(date, note) VALUES (?, '')", (d.isoformat(),))
            store.db.commit()
        d += timedelta(days=1)
    for sym, name, kind, qty, price, cost in [("AAPL", "Apple", "stock", 12, 230.0, 2100), ("VT", "Vanguard Total World", "etf", 40, 118.0, 4300),
                                             ("BTC-USD", "Bitcoin", "crypto", 0.05, 47000.0, 1900)]:
        hid = store.save("holdings", {"account_id": acc["Брокерский счёт"], "symbol": sym, "name": name, "kind": kind,
                                      "quantity": qty, "price": price, "currency": "USD", "cost": cost, "auto": 0})
        for weeks in range(24, 0, -1):
            day = ref - timedelta(weeks=weeks)
            store.db.execute("INSERT OR REPLACE INTO holding_history VALUES (?,?,?,?)",
                             (hid, day.isoformat(), qty, price * (0.85 + 0.15 * (24 - weeks) / 24 + rnd.uniform(-0.03, 0.03))))
        store.db.commit()
    for months_ago, arr in [(6, 600_000), (3, 750_000), (0, 900_000)]:
        store.save("valuations", {"company": "Своя компания", "date": finance.iso(finance.add_months(ref, -months_ago)),
                                  "method": "arr", "share_pct": 30, "arr": arr, "multiple": 5, "discount_pct": 30,
                                  "currency": "USD", "note": "выручка в год × 5, скидка за неликвидность 30%"})
    for name, amt, cad, start, end, cat in [("Аренда квартиры", 1400, "monthly", 1, None, "Жильё"),
                                            ("Платёж по автокредиту", 340, "monthly", 1, 24, "Кредиты и проценты"),
                                            ("Мобильная связь и интернет", 45, "monthly", 12, None, "Коммунальные и связь"),
                                            ("Спортзал", 90, "monthly", 3, None, "Спорт"),
                                            ("Страховка машины", 620, "yearly", 20, None, "Транспорт"),
                                            ("Стриминг и облако", 25, "monthly", 15, None, "Подписки")]:
        first = ref.replace(day=start)
        store.save("payments", {"name": name, "kind": "expense", "amount": amt, "currency": "EUR", "cadence": cad,
                                "start": first.isoformat(), "category_id": cats[cat],
                                "end": finance.iso(finance.add_months(first, end)) if end else None})
    store.save("payments", {"name": "Зарплата", "kind": "income", "amount": 5200, "currency": "EUR",
                            "cadence": "monthly", "start": ref.replace(day=5).isoformat(),
                            "category_id": cats["Зарплата и выплаты"]})
    store.save("goals", {"name": "Новый ноутбук", "amount": 3200, "currency": "EUR",
                         "deadline": finance.iso(finance.add_months(ref, 4)), "saved": 900, "priority": 1})
    store.save("goals", {"name": "Отпуск летом", "amount": 4500, "currency": "EUR",
                         "deadline": finance.iso(finance.add_months(ref, 7)), "saved": 1200, "priority": 2})
    store.save("goals", {"name": "Первый взнос за квартиру", "amount": 60000, "currency": "EUR",
                         "deadline": finance.iso(finance.add_months(ref, 36)), "account_id": acc["Накопительный счёт"],
                         "priority": 3})


if __name__ == "__main__":
    seed(finance.Store())
    print("seeded", finance.DB_PATH)
