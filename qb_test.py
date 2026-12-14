"""
Read-only connection test for QuickBooks Desktop via the QuickBooks SDK (qbXML).

Asks the running QuickBooks for company info and the active customer list.
Sends only *Query* requests -- nothing is added, changed or deleted.

First run: QuickBooks pops up an "application is requesting access" window.
An Admin must approve it (choose "Yes, always...").
"""
import sys
import xml.etree.ElementTree as ET

import win32com.client

APP_NAME = "LMC Claude Reader"
QBXML_VERSION = "13.0"
CT_LOCAL_QBD = 1        # connection type: local QuickBooks Desktop
OM_DONT_CARE = 2        # open mode: use whatever file is already open


def wrap(body: str) -> str:
    return (
        f'<?xml version="1.0" encoding="utf-8"?>'
        f'<?qbxml version="{QBXML_VERSION}"?>'
        f'<QBXML><QBXMLMsgsRq onError="stopOnError">{body}</QBXMLMsgsRq></QBXML>'
    )


def query(rp, ticket, body: str) -> ET.Element:
    resp = rp.ProcessRequest(ticket, wrap(body))
    root = ET.fromstring(resp)
    rs = root.find("./QBXMLMsgsRs/*")
    code = rs.get("statusCode")
    if code not in ("0", "1"):  # 1 = no matching records
        raise RuntimeError(f"QuickBooks error {code}: {rs.get('statusMessage')}")
    return rs


def main():
    rp = win32com.client.Dispatch("QBXMLRP2.RequestProcessor")
    print("Connecting to QuickBooks (approve the access window in QuickBooks if it appears) ...")
    rp.OpenConnection2("", APP_NAME, CT_LOCAL_QBD)
    ticket = rp.BeginSession("", OM_DONT_CARE)
    try:
        print(f"Connected. Company file: {rp.GetCurrentCompanyFileName(ticket)}\n")

        rs = query(rp, ticket, "<CompanyQueryRq/>")
        c = rs.find("CompanyRet")
        print("COMPANY")
        print(f"  Name : {c.findtext('CompanyName')}")
        print(f"  Legal: {c.findtext('LegalCompanyName')}")
        addr = c.find("Address")
        if addr is not None:
            print("  Addr : " + ", ".join(e.text for e in addr if e.text))
        print()

        rs = query(rp, ticket,
                   "<CustomerQueryRq>"
                   "<ActiveStatus>ActiveOnly</ActiveStatus>"
                   "<IncludeRetElement>FullName</IncludeRetElement>"
                   "<IncludeRetElement>TotalBalance</IncludeRetElement>"
                   "</CustomerQueryRq>")
        custs = [(r.findtext("FullName"), float(r.findtext("TotalBalance") or 0))
                 for r in rs.findall("CustomerRet")]
        with_bal = sorted([x for x in custs if x[1]], key=lambda x: -x[1])
        print(f"ACTIVE CUSTOMERS: {len(custs)}  (with open balance: {len(with_bal)}, "
              f"total ${sum(b for _, b in with_bal):,.2f})")
        print("  Top 10 open balances:")
        for name, bal in with_bal[:10]:
            print(f"    {bal:>13,.2f}  {name}")
    finally:
        rp.EndSession(ticket)
        rp.CloseConnection()
        print("\nSession closed.")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print(f"FAILED: {e}", file=sys.stderr)
        sys.exit(1)
