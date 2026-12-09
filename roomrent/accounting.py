import json
from datetime import date, timedelta
from decimal import Decimal

from .store import (
    CHARGES, CURRENCIES, FormError, add, as_text, calendar_date, choice, clean, decimal_value,
    integer, many, minor_units, one, require, rounded_minor,
)


def month_number(value, label):
    day = calendar_date(f"{value}-01", label, future=True)
    return day.year * 12 + day.month - 1


def month_text(number):
    year, month = divmod(number, 12)
    return f"{year:04}-{month + 1:02}"


def expenses_for_month(db, month, khr_per_usd=None):
    index = month_number(month, "Reporting month")
    covered = dict.fromkeys(CURRENCIES, 0)
    paid = dict.fromkeys(CURRENCIES, 0)
    rows = many(db, """
        SELECT * FROM expenses WHERE (first_month<=? AND first_month+months>?) OR substr(paid_on,1,7)=?
        ORDER BY first_month DESC,id DESC
    """, (index, index, month))
    for row in rows:
        first = row.pop("first_month")
        months = row["months"]
        amount, currency = row["amount"], row["currency"]
        offset = index - first
        share, remainder = divmod(amount, months)
        row["starts_in"] = month_text(first)
        row["ends_in"] = month_text(first + months - 1)
        row["covered_this_month"] = share + int(offset < remainder) if 0 <= offset < months else 0
        row["paid_this_month"] = amount if row["paid_on"] and row["paid_on"][:7] == month else 0
        covered[currency] += row["covered_this_month"]
        paid[currency] += row["paid_this_month"]
    next_month = month_text(index + 1)
    return {"month": month, "covered": covered, "paid": paid, "expenses": rows,
            "cash": cash_for_month(db, month, next_month, paid),
            "profit_loss": profit_loss(db, month, next_month, covered, khr_per_usd)}


def profit_loss(db, month, next_month, expenses, khr_per_usd):
    first, last = date.fromisoformat(f"{month}-01"), date.fromisoformat(f"{next_month}-01")
    revenue = {kind: dict.fromkeys(CURRENCIES, 0) for kind in ("rent", *CHARGES)}
    drafts = 0
    for invoice in many(db, """
        SELECT period_start,period_end,status,snapshot FROM invoices
        WHERE status IN ('issued','draft') AND period_start<? AND period_end>=?
    """, (last.isoformat(), first.isoformat())):
        start = date.fromisoformat(invoice["period_start"])
        end = max(date.fromisoformat(invoice["period_end"]), start + timedelta(days=1))
        overlap_start = max(start, first)
        days_in_month = (min(end, last) - overlap_start).days
        if days_in_month <= 0:
            continue
        if invoice["status"] == "draft":
            drafts += 1
            continue
        offset = (overlap_start - start).days
        for line in json.loads(invoice["snapshot"])["lines"]:
            # Assign leftover minor units to the first days so monthly shares add up to the invoice.
            daily, remainder = divmod(line["amount"], (end - start).days)
            share = daily * days_in_month + min(days_in_month, max(0, remainder - offset))
            revenue[line["kind"]][line["currency"]] += share
    income = {currency: sum(amounts[currency] for amounts in revenue.values()) for currency in CURRENCIES}
    net = {currency: income[currency] - expenses[currency] for currency in CURRENCIES}
    report = {"revenue": revenue, "income": income, "expenses": expenses, "net": net, "drafts": drafts}
    if khr_per_usd not in (None, ""):
        rate = decimal_value(khr_per_usd, "KHR per USD", 2)
        if not rate:
            raise FormError("Enter an exchange rate greater than zero.")
        report["khr_per_usd"] = as_text(rate)
        report["net_usd"] = rounded_minor(Decimal(net["USD"]) / 100 + Decimal(net["KHR"]) / rate, "USD")
    return report


def cash_for_month(db, month, next_month, expenses):
    totals = {key: dict.fromkeys(CURRENCIES, 0) for key in
              ("received", "rent_refunds", "deposits_received", "deposit_refunds")}
    rows = many(db, """
        WITH movements(kind, currency, amount, on_date) AS (
            SELECT 'received', p.currency, p.amount, p.on_date FROM payments p
            JOIN invoices i ON i.id=p.invoice
            WHERE p.method IN ('cash','bank') AND p.reversed_reason IS NULL AND i.status='issued'
            UNION ALL SELECT 'received', l.rent_currency, m.advance, m.received_on
            FROM move_in_bills m JOIN leases l ON l.id=m.lease
            UNION ALL SELECT 'rent_refunds', l.rent_currency, m.refund, m.refunded_on
            FROM move_in_bills m JOIN leases l ON l.id=m.lease
            UNION ALL SELECT 'deposits_received', deposit_currency, deposit, deposit_on FROM leases
            UNION ALL SELECT 'deposit_refunds', l.deposit_currency, s.amount, s.on_date
            FROM settlements s JOIN leases l ON l.id=s.lease WHERE s.kind='refund'
        )
        SELECT kind,currency,SUM(amount) AS amount FROM movements
        WHERE on_date>=? AND on_date<? AND amount>0 GROUP BY kind,currency
    """, (f"{month}-01", f"{next_month}-01"))
    for row in rows:
        totals[row["kind"]][row["currency"]] = row["amount"]
    totals["net"] = {
        currency: totals["received"][currency] - totals["rent_refunds"][currency] - expenses[currency]
        + totals["deposits_received"][currency] - totals["deposit_refunds"][currency]
        for currency in CURRENCIES
    }
    return totals


def save_expense(db, data, expense_id=None):
    description = clean(data.get("description"), "Expense description", 120, True)
    currency = choice(data.get("currency"), CURRENCIES, "Currency")
    amount = minor_units(data.get("amount"), currency, "Total amount")
    if amount <= 0:
        raise FormError("Enter a total amount greater than zero.")
    first = month_number(data.get("starts_in"), "First month covered")
    months = integer(data.get("months"), "Months covered", 1, 2101 * 12 - first)
    paid_on = calendar_date(data.get("paid_on"), "Date paid", optional=True)
    note = clean(data.get("note"), "Note", 400)
    values = (description, amount, currency, first, months, paid_on.isoformat() if paid_on else None, note)
    if expense_id is None:
        return add(db, """
            INSERT INTO expenses(description,amount,currency,first_month,months,paid_on,note)
            VALUES (?,?,?,?,?,?,?)
        """, values)
    require(one(db, "SELECT id FROM expenses WHERE id=?", (expense_id,)), "Expense not found.")
    db.execute("""
        UPDATE expenses SET description=?,amount=?,currency=?,first_month=?,months=?,paid_on=?,note=? WHERE id=?
    """, (*values, expense_id))
    return expense_id
