from .store import CURRENCIES, FormError, add, calendar_date, choice, clean, integer, many, minor_units, one, require


def month_number(value, label):
    day = calendar_date(f"{value}-01", label, future=True)
    return day.year * 12 + day.month - 1


def month_text(number):
    year, month = divmod(number, 12)
    return f"{year:04}-{month + 1:02}"


def expenses_for_month(db, month):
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
    return {"month": month, "covered": covered, "paid": paid, "expenses": rows,
            "cash": cash_for_month(db, month, month_text(index + 1), paid)}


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
