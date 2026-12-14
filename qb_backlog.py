"""
Open sales order backlog from QuickBooks Desktop (read-only).

Backlog = remaining, not-yet-invoiced value of open sales orders:
  per line  (Quantity - Invoiced) * Rate
  skipping  orders that are fully invoiced or manually closed, and closed lines.
Lines with no quantity (amount-only) count in full unless marked invoiced.

Writes qb_backlog_lines.csv with every open line.
"""
import csv
import sys
from collections import defaultdict
from datetime import date

from qb import QB, num


def lines_of(so):
    for el in so:
        if el.tag == "SalesOrderLineRet":
            yield el
        elif el.tag == "SalesOrderLineGroupRet":
            yield from el.findall("SalesOrderLineRet")


def remaining(line) -> float:
    if line.findtext("IsManuallyClosed") == "true":
        return 0.0
    amount = num(line, "Amount")
    qty = line.findtext("Quantity")
    if qty in (None, ""):
        return 0.0 if num(line, "Invoiced") else amount
    qty = float(qty)
    if qty == 0:
        return 0.0
    rate = num(line, "Rate", amount / qty)
    return max(qty - num(line, "Invoiced"), 0.0) * rate


def main():
    rows, orders = [], {}
    with QB() as qb:
        for so in qb.query_all("SalesOrderQueryRq", "<IncludeLineItems>true</IncludeLineItems>"):
            if so.findtext("IsFullyInvoiced") == "true" or so.findtext("IsManuallyClosed") == "true":
                continue
            ref, cust = so.findtext("RefNumber"), so.findtext("CustomerRef/FullName")
            txn, ship = so.findtext("TxnDate"), so.findtext("ShipDate") or ""
            for ln in lines_of(so):
                rem = remaining(ln)
                if rem <= 0.005:
                    continue
                rows.append([ref, txn, ship, cust, ln.findtext("ItemRef/FullName") or "",
                             (ln.findtext("Desc") or "").replace("\n", " ")[:80],
                             ln.findtext("Quantity") or "", ln.findtext("Invoiced") or "",
                             ln.findtext("Rate") or "", round(rem, 2)])
                o = orders.setdefault(ref, {"cust": cust, "txn": txn, "ship": ship, "amt": 0.0})
                o["amt"] += rem

    with open("qb_backlog_lines.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["SO#", "Date", "Ship Date", "Customer", "Item", "Desc",
                    "Qty", "Invoiced", "Rate", "Remaining $"])
        w.writerows(rows)

    total = sum(o["amt"] for o in orders.values())
    by_cust = defaultdict(float)
    for o in orders.values():
        by_cust[o["cust"]] += o["amt"]
    today = date.today().isoformat()
    past_due = sum(o["amt"] for o in orders.values() if o["ship"] and o["ship"] < today)

    print(f"OPEN BACKLOG: ${total:,.2f}  ({len(orders)} open sales orders, {len(rows)} lines, "
          f"{len(by_cust)} customers)")
    print(f"  Past ship date: ${past_due:,.2f}\n")
    print("BY CUSTOMER (top 15)")
    for c, a in sorted(by_cust.items(), key=lambda x: -x[1])[:15]:
        print(f"  {a:>13,.2f}  {c}")
    print("\nLARGEST ORDERS (top 15)")
    for ref, o in sorted(orders.items(), key=lambda x: -x[1]["amt"])[:15]:
        print(f"  {o['amt']:>13,.2f}  SO {ref:<8} {o['txn']}  ship {o['ship'] or '-':<10}  {o['cust']}")
    print("\nBY ORDER AGE")
    buckets = defaultdict(float)
    for o in orders.values():
        buckets[o["txn"][:4]] += o["amt"]
    for y in sorted(buckets):
        print(f"  {y}: ${buckets[y]:,.2f}")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print(f"FAILED: {e}", file=sys.stderr)
        sys.exit(1)
