"""
Copy QuickBooks Desktop data into a local SQLite database (read-only on the QuickBooks side).

    python qb_sync.py                 # incremental: lists in full, transactions changed since last run
    python qb_sync.py --full          # rebuild everything from scratch
    python qb_sync.py --only Invoice SalesOrder Customer   # just these entities

Database: qb_data/quickbooks.sqlite  (gitignored -- it holds company financials)

Table and column names follow QODBC conventions (doc.qodbc.com) so QODBC-style SQL mostly works:
  * nested fields are concatenated:  CustomerRef/FullName -> CustomerRefFullName
  * line tables repeat the header columns, then line columns with the line prefix:
      SalesOrderLine.SalesOrderLineItemRefFullName, BillItemLine.ItemLineQuantity, ...
  * custom fields become CustomField<Name> columns
  * booleans are 1/0, money/quantity fields are numbers, dates are ISO text
Join keys: ListID (lists), TxnID / TxnLineID (transactions), <X>RefListID (references).
"""
import argparse
import os
import re
import sqlite3
import sys
import time
from collections import defaultdict
from datetime import datetime, timedelta

from qb import QB

HERE = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(HERE, "qb_data", "quickbooks.sqlite")

# --------------------------------------------------------------------------- entity config
# Child spec: (element tag, table, column prefix, group tag, group prefix)
def C(tag, table, prefix=None, group=None, gprefix=None):
    return (tag, table, prefix if prefix is not None else tag.removesuffix("Ret"), group, gprefix)


LINKED = lambda t: C("LinkedTxn", f"{t}LinkedTxn", "LinkedTxn")

# Lists: full refresh each run.  rq -> {RetTag: (table, [children])}
LISTS = {
    "CompanyQueryRq":           {"CompanyRet": ("Company", [])},
    "PreferencesQueryRq":       {"PreferencesRet": ("Preferences", [])},
    "AccountQueryRq":           {"AccountRet": ("Account", [])},
    "ClassQueryRq":             {"ClassRet": ("Class", [])},
    "CustomerQueryRq":          {"CustomerRet": ("Customer", [
                                    C("ShipToAddress", "CustomerShipToAddress"),
                                    C("ContactsRet", "CustomerContacts", "Contacts"),
                                    C("AdditionalNotesRet", "CustomerAddtionalNote", "AdditionalNotes")])},
    "VendorQueryRq":            {"VendorRet": ("Vendor", [
                                    C("ContactsRet", "VendorContacts", "Contacts"),
                                    C("AdditionalNotesRet", "VendorAdditionalNote", "AdditionalNotes")])},
    "EmployeeQueryRq":          {"EmployeeRet": ("Employee", [
                                    C("AdditionalNotesRet", "EmployeeAddtionalNote", "AdditionalNotes")])},
    "OtherNameQueryRq":         {"OtherNameRet": ("OtherName", [])},
    "ItemQueryRq": {
        "ItemServiceRet":           ("ItemService", []),
        "ItemInventoryRet":         ("ItemInventory", []),
        "ItemInventoryAssemblyRet": ("ItemInventoryAssembly", [
                                        C("ItemInventoryAssemblyLine", "ItemInventoryAssemblyLine")]),
        "ItemNonInventoryRet":      ("ItemNonInventory", []),
        "ItemOtherChargeRet":       ("ItemOtherCharge", []),
        "ItemSubtotalRet":          ("ItemSubtotal", []),
        "ItemDiscountRet":          ("ItemDiscount", []),
        "ItemPaymentRet":           ("ItemPayment", []),
        "ItemSalesTaxRet":          ("ItemSalesTax", []),
        "ItemSalesTaxGroupRet":     ("ItemSalesTaxGroup", [
                                        C("ItemSalesTaxRef", "ItemSalesTaxGroupLine")]),
        "ItemGroupRet":             ("ItemGroup", [C("ItemGroupLine", "ItemGroupLine")]),
        "ItemFixedAssetRet":        ("ItemFixedAsset", []),
    },
    "ItemSitesQueryRq":         {"ItemSitesRet": ("ItemSites", [])},
    "InventorySiteQueryRq":     {"InventorySiteRet": ("InventorySite", [])},
    "StandardTermsQueryRq":     {"StandardTermsRet": ("StandardTerms", [])},
    "DateDrivenTermsQueryRq":   {"DateDrivenTermsRet": ("DateDrivenTerms", [])},
    "SalesRepQueryRq":          {"SalesRepRet": ("SalesRep", [])},
    "ShipMethodQueryRq":        {"ShipMethodRet": ("ShipMethod", [])},
    "PaymentMethodQueryRq":     {"PaymentMethodRet": ("PaymentMethod", [])},
    "CustomerTypeQueryRq":      {"CustomerTypeRet": ("CustomerType", [])},
    "VendorTypeQueryRq":        {"VendorTypeRet": ("VendorType", [])},
    "JobTypeQueryRq":           {"JobTypeRet": ("JobType", [])},
    "CustomerMsgQueryRq":       {"CustomerMsgRet": ("CustomerMsg", [])},
    "SalesTaxCodeQueryRq":      {"SalesTaxCodeRet": ("SalesTaxCode", [])},
    "PriceLevelQueryRq":        {"PriceLevelRet": ("PriceLevel", [
                                    C("PriceLevelPerItemRet", "PriceLevelPerItem")])},
    "UnitOfMeasureSetQueryRq":  {"UnitOfMeasureSetRet": ("UnitOfMeasureSet", [
                                    C("RelatedUnit", "UnitOfMeasureSetRelatedUnit"),
                                    C("DefaultUnit", "UnitOfMeasureSetDefaultUnit")])},
    "CurrencyQueryRq":          {"CurrencyRet": ("Currency", [])},
    "BillingRateQueryRq":       {"BillingRateRet": ("BillingRate", [
                                    C("BillingRatePerItemRet", "BillingRateLine")])},
    "VehicleQueryRq":           {"VehicleRet": ("Vehicle", [])},
    "TemplateQueryRq":          {"TemplateRet": ("Template", [])},
    "ToDoQueryRq":              {"ToDoRet": ("ToDo", [])},
    "PayrollItemWageQueryRq":   {"PayrollItemWageRet": ("PayrollItemWage", [])},
    "PayrollItemNonWageQueryRq": {"PayrollItemNonWageRet": ("PayrollItemNonWage", [])},
    "WorkersCompCodeQueryRq":   {"WorkersCompCodeRet": ("WorkersCompCode", [
                                    C("RateHistory", "WorkersCompCodeRateHistory")])},
}
ITEM_TYPES = LISTS["ItemQueryRq"]

# Transactions: incremental.  name -> (ret tag, [children], has IncludeLineItems, has IncludeLinkedTxns)
SALES_LINE = lambda t: C(f"{t}LineRet", f"{t}Line", f"{t}Line", f"{t}LineGroupRet", f"{t}LineGroup")
EXP_ITEM = lambda t: [C("ExpenseLineRet", f"{t}ExpenseLine", "ExpenseLine"),
                      C("ItemLineRet", f"{t}ItemLine", "ItemLine", "ItemGroupLineRet", "ItemGroupLine")]
TXNS = {
    "SalesOrder":            ([SALES_LINE("SalesOrder"), LINKED("SalesOrder")], True, True),
    "Invoice":               ([SALES_LINE("Invoice"), LINKED("Invoice")], True, True),
    "Estimate":              ([SALES_LINE("Estimate"), LINKED("Estimate")], True, True),
    "CreditMemo":            ([SALES_LINE("CreditMemo"), LINKED("CreditMemo")], True, True),
    "SalesReceipt":          ([SALES_LINE("SalesReceipt")], True, False),
    "ReceivePayment":        ([C("AppliedToTxnRet", "ReceivePaymentLine", "AppliedToTxn")], True, False),
    "Charge":                ([LINKED("Charge")], False, True),
    "ARRefundCreditCard":    ([C("RefundAppliedToTxnRet", "ARRefundCreditCardRefundAppliedTo",
                                 "RefundAppliedToTxn")], False, False),
    "PurchaseOrder":         ([SALES_LINE("PurchaseOrder"), LINKED("PurchaseOrder")], True, True),
    "ItemReceipt":           (EXP_ITEM("ItemReceipt") + [LINKED("ItemReceipt")], True, True),
    "Bill":                  (EXP_ITEM("Bill") + [LINKED("Bill")], True, True),
    "VendorCredit":          (EXP_ITEM("VendorCredit") + [LINKED("VendorCredit")], True, True),
    "BillPaymentCheck":      ([C("AppliedToTxnRet", "BillPaymentCheckLine", "AppliedToTxn")], True, False),
    "BillPaymentCreditCard": ([C("AppliedToTxnRet", "BillPaymentCreditCardLine", "AppliedToTxn")], True, False),
    "Check":                 (EXP_ITEM("Check"), True, True),
    "CreditCardCharge":      (EXP_ITEM("CreditCardCharge"), True, False),
    "CreditCardCredit":      (EXP_ITEM("CreditCardCredit"), True, False),
    "Deposit":               ([C("DepositLineRet", "DepositLine")], True, False),
    "JournalEntry":          ([C("JournalDebitLine", "JournalEntryDebitLine", "JournalDebitLine"),
                               C("JournalCreditLine", "JournalEntryCreditLine", "JournalCreditLine")],
                              True, False),
    "InventoryAdjustment":   ([C("InventoryAdjustmentLineRet", "InventoryAdjustmentLine")], True, False),
    "BuildAssembly":         ([C("ComponentItemLineRet", "BuildAssemblyComponentItemLine",
                                 "ComponentItemLine")], False, False),
    "TransferInventory":     ([C("TransferInventoryLineRet", "TransferInventoryLine")], True, False),
    "SalesTaxPaymentCheck":  ([C("SalesTaxPaymentCheckLineRet", "SalesTaxPaymentCheckLine")], True, False),
    "TimeTracking":          ([], False, False),
    "VehicleMileage":        ([], False, False),
    "Transfer":              ([], False, False),
}
EXTRA_INCLUDE = {"BuildAssembly": "<IncludeComponentLineItems>true</IncludeComponentLineItems>"}
NO_DELETE_TYPE = {"Transfer"}  # not a TxnDelType in qbXML 13

# --------------------------------------------------------------------------- flattening
NUMERIC = re.compile(r"(Amount|Quantity|Qty|Rate|Balance|Price|Cost|Total|Subtotal|Invoiced|"
                     r"OnHand|OnOrder|OnSalesOrder|Percent|ReorderPoint|Max|Received|Hours|"
                     r"Value|Limit|Odometer|Miles|Discount)$")
DURATION = re.compile(r"^PT(\d+)H(\d+)M(\d+)S$")


def sanitize(s):
    return re.sub(r"[^0-9A-Za-z]", "", s or "")


def convert(tag, text):
    if text is None:
        return None
    if text in ("true", "false"):
        return 1 if text == "true" else 0
    if NUMERIC.search(tag):
        try:
            return float(text)
        except ValueError:
            m = DURATION.match(text)  # TimeTracking Duration "PT8H30M0S"
            if m:
                return int(m[1]) + int(m[2]) / 60 + int(m[3]) / 3600
    return text


def put(row, col, val):
    if col in row and row[col] not in (None, ""):
        row[col] = f"{row[col]} | {val}"
    else:
        row[col] = val


def flatten(el, prefix="", row=None, skip=()):
    row = {} if row is None else row
    for ch in el:
        tag = ch.tag
        if tag in skip:
            continue
        if tag == "DataExtRet":
            put(row, f"{prefix}CustomField{sanitize(ch.findtext('DataExtName'))}", ch.findtext("DataExtValue"))
        elif tag == "AdditionalContactRef":
            put(row, prefix + sanitize(ch.findtext("ContactName")), ch.findtext("ContactValue"))
        elif len(ch):
            flatten(ch, prefix + tag, row)
        else:
            put(row, prefix + tag, convert(tag, ch.text))
    return row


def explode(ret, children):
    """Header row + {child_table: [rows]} for one Ret element."""
    skip = set()
    for tag, _, _, group, _ in children:
        skip.add(tag)
        if group:
            skip.add(group)
    head = flatten(ret, skip=skip)
    kids = defaultdict(list)
    for tag, table, prefix, group, gprefix in children:
        for el in ret:
            if el.tag == tag:
                kids[table].append(flatten(el, prefix, dict(head)))
            elif group and el.tag == group:
                g = flatten(el, gprefix, dict(head), skip={tag})
                subs = el.findall(tag)
                kids[table].extend(flatten(s, prefix, dict(g)) for s in subs) if subs else kids[table].append(g)
    return head, kids


# --------------------------------------------------------------------------- sqlite
class DB:
    def __init__(self, path):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        self.con = sqlite3.connect(path)
        self.con.execute("PRAGMA journal_mode=WAL")
        self.cols = {}
        self.con.execute("CREATE TABLE IF NOT EXISTS _sync_state "
                         "(entity TEXT PRIMARY KEY, from_modified TEXT, rows INTEGER, synced_at TEXT)")

    def columns(self, table):
        if table not in self.cols:
            info = self.con.execute(f'PRAGMA table_info("{table}")').fetchall()
            self.cols[table] = {r[1].lower(): r[1] for r in info}
        return self.cols[table]

    def drop(self, table):
        self.con.execute(f'DROP TABLE IF EXISTS "{table}"')
        self.cols.pop(table, None)

    def insert(self, table, rows):
        if not rows:
            return
        have = self.columns(table)
        new = []
        for r in rows:
            for k in r:
                if k.lower() not in have:
                    have[k.lower()] = k
                    new.append(k)
        if not self.con.execute("SELECT 1 FROM sqlite_master WHERE name=?", (table,)).fetchone():
            self.con.execute(f'CREATE TABLE "{table}" ({", ".join(f"{chr(34)}{c}{chr(34)}" for c in new)})')
            for key in ("ListID", "TxnID", "TxnLineID"):
                if key.lower() in have:
                    self.con.execute(f'CREATE INDEX "ix_{table}_{key}" ON "{table}" ("{have[key.lower()]}")')
        else:
            for c in new:
                self.con.execute(f'ALTER TABLE "{table}" ADD COLUMN "{c}"')
        for r in rows:
            cols = [have[k.lower()] for k in r]
            self.con.execute(f'INSERT INTO "{table}" ({", ".join(f"{chr(34)}{c}{chr(34)}" for c in cols)}) '
                             f'VALUES ({", ".join("?" * len(cols))})', list(r.values()))

    def delete_txns(self, table, ids):
        if ids and self.con.execute("SELECT 1 FROM sqlite_master WHERE name=?", (table,)).fetchone():
            for i in range(0, len(ids), 500):
                chunk = ids[i:i + 500]
                self.con.execute(f'DELETE FROM "{table}" WHERE TxnID IN ({",".join("?" * len(chunk))})', chunk)

    def state(self, entity):
        r = self.con.execute("SELECT from_modified FROM _sync_state WHERE entity=?", (entity,)).fetchone()
        return r[0] if r else None

    def set_state(self, entity, from_modified, rows):
        self.con.execute("INSERT OR REPLACE INTO _sync_state VALUES (?,?,?,?)",
                         (entity, from_modified, rows, datetime.now().isoformat(timespec="seconds")))


# --------------------------------------------------------------------------- QuickBooks pulls
def pull(qb, rq, attempts, page):
    """Yield Ret elements, trying request variants until one is accepted."""
    last = None
    for inner, use_iter in attempts:
        yielded = False
        try:
            gen = qb.query_all(rq, inner, page) if use_iter else \
                (e for e in qb.query(rq, inner) if e.tag.endswith("Ret"))
            for e in gen:
                yielded = True
                yield e
            return
        except Exception as e:  # unsupported element/iterator/feature: try a simpler request
            if yielded:         # failed mid-stream: don't restart and duplicate
                raise
            last = e
    raise last


def sync_list(qb, db, rq, types, log):
    t0, counts = time.time(), defaultdict(int)
    rows, kids = defaultdict(list), defaultdict(list)
    attempts = [("<ActiveStatus>All</ActiveStatus><OwnerID>0</OwnerID>", True),
                ("<ActiveStatus>All</ActiveStatus>", True),
                ("<ActiveStatus>All</ActiveStatus>", False),
                ("", False)]
    for ret in pull(qb, rq, attempts, 500):
        if ret.tag not in types:
            continue
        table, children = types[ret.tag]
        head, k = explode(ret, children)
        rows[table].append(head)
        for t, r in k.items():
            kids[t].extend(r)
        counts[table] += 1
    with db.con:
        for table, children in types.values():
            db.drop(table)
            for c in children:
                db.drop(c[1])
            db.insert(table, rows.get(table, []))
            for c in children:
                db.insert(c[1], kids.get(c[1], []))
        if rq == "ItemQueryRq":  # QODBC-style union of every item type
            db.drop("Item")
            union = [dict(Type=tag.removesuffix("Ret"), **r)
                     for tag, (table, _) in types.items() for r in rows.get(table, [])]
            db.insert("Item", union)
    log(f"  {rq.removesuffix('QueryRq'):<22} " +
        (", ".join(f"{t} {n}" for t, n in counts.items()) or "0") + f"  ({time.time() - t0:.0f}s)")


def sync_txn(qb, db, name, full, log):
    children, lines, linked = TXNS[name]
    t0 = time.time()
    since = None if full else db.state(name)
    started = (datetime.now() - timedelta(minutes=10)).strftime("%Y-%m-%dT%H:%M:%S")
    tables = [name] + [c[1] for c in children]
    if since is None:
        for t in tables:
            db.drop(t)
    filt = (f"<ModifiedDateRangeFilter><FromModifiedDate>{since}</FromModifiedDate>"
            f"</ModifiedDateRangeFilter>") if since else ""
    inc = (("<IncludeLineItems>true</IncludeLineItems>" if lines else "") + EXTRA_INCLUDE.get(name, "") +
           ("<IncludeLinkedTxns>true</IncludeLinkedTxns>" if linked else ""))
    attempts = [(filt + inc + "<OwnerID>0</OwnerID>", True), (filt + inc, True), (filt + inc, False)]
    n, batch = 0, []

    def flush():
        heads, kids = [], defaultdict(list)
        for ret in batch:
            h, k = explode(ret, children)
            heads.append(h)
            for t, r in k.items():
                kids[t].extend(r)
        ids = [h["TxnID"] for h in heads]
        with db.con:
            for t in tables:
                db.delete_txns(t, ids)
            db.insert(name, heads)
            for t, r in kids.items():
                db.insert(t, r)
        batch.clear()

    for ret in pull(qb, f"{name}QueryRq", attempts, 100 if lines else 500):
        batch.append(ret)
        n += 1
        if len(batch) >= 500:
            flush()
            log(f"    {name}: {n:,} ...")
    flush()
    with db.con:
        db.set_state(name, started, n)
    log(f"  {name:<22} {n:,} {'changed' if since else 'total'}  ({time.time() - t0:.0f}s)")


def sync_deletes(qb, db, names, prev, log):
    since = min(filter(None, (prev.get(n) for n in names)), default=None)
    if not since:
        return
    types = "".join(f"<TxnDelType>{n}</TxnDelType>" for n in names if n not in NO_DELETE_TYPE)
    rs = qb.query("TxnDeletedQueryRq", types + f"<DeletedDateRangeFilter><FromDeletedDate>{since}"
                                               f"</FromDeletedDate></DeletedDateRangeFilter>")
    gone = defaultdict(list)
    for r in rs.findall("TxnDeletedRet"):
        gone[r.findtext("TxnDelType")].append(r.findtext("TxnID"))
    with db.con:
        for typ, ids in gone.items():
            if typ in TXNS:
                for t in [typ] + [c[1] for c in TXNS[typ][0]]:
                    db.delete_txns(t, ids)
    if gone:
        log("  deleted in QuickBooks: " + ", ".join(f"{t} {len(i)}" for t, i in gone.items()))


# --------------------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--full", action="store_true", help="rebuild transactions from scratch")
    ap.add_argument("--only", nargs="+", help="entity names, e.g. Customer Invoice SalesOrder")
    ap.add_argument("--db", default=DB_PATH)
    a = ap.parse_args()
    only = {s.lower() for s in a.only} if a.only else None

    db, failed, t0 = DB(a.db), [], time.time()
    logf = open(os.path.join(os.path.dirname(a.db), "qb_sync.log"), "a", encoding="utf-8")

    def log(msg):
        line = f"{datetime.now():%H:%M:%S} {msg}"
        print(line, flush=True)
        logf.write(line + "\n")
        logf.flush()

    prev = {n: db.state(n) for n in TXNS}
    log(f"=== QuickBooks -> {a.db} ({'full' if a.full else 'incremental'})")
    with QB() as qb:
        log("Lists:")
        for rq, types in LISTS.items():
            names = {rq.removesuffix("QueryRq").lower()} | {t.lower() for t, _ in types.values()}
            if only and not (only & names):
                continue
            try:
                sync_list(qb, db, rq, types, log)
            except Exception as e:
                failed.append(rq)
                log(f"  {rq.removesuffix('QueryRq'):<22} SKIPPED: {str(e)[:150]}")
        log("Transactions:")
        done = []
        for name in TXNS:
            if only and name.lower() not in only:
                continue
            try:
                sync_txn(qb, db, name, a.full, log)
                done.append(name)
            except Exception as e:
                failed.append(name)
                log(f"  {name:<22} SKIPPED: {str(e)[:150]}")
        if not a.full:
            try:
                sync_deletes(qb, db, done, prev, log)
            except Exception as e:
                log(f"  deleted-transaction check failed: {str(e)[:150]}")
    log(f"=== done in {(time.time() - t0) / 60:.1f} min" + (f"; skipped: {', '.join(failed)}" if failed else ""))


if __name__ == "__main__":
    main()
