"""
Read-only helper for QuickBooks Desktop via the QuickBooks SDK (qbXML).

    from qb import QB
    with QB() as qb:
        for so in qb.query_all("SalesOrderQueryRq", "<IncludeLineItems>true</IncludeLineItems>"):
            ...

Only *Query* requests are allowed -- query() refuses anything else.
QuickBooks must be open on this PC with the company file loaded.
App "LMC Claude Reader" is already authorized in the company file.
"""
import xml.etree.ElementTree as ET

import win32com.client

APP_NAME = "LMC Claude Reader"
QBXML_VERSION = "13.0"


def _wrap(body: str) -> str:
    return (
        f'<?xml version="1.0" encoding="utf-8"?>'
        f'<?qbxml version="{QBXML_VERSION}"?>'
        f'<QBXML><QBXMLMsgsRq onError="stopOnError">{body}</QBXMLMsgsRq></QBXML>'
    )


def num(el, tag, default=0.0) -> float:
    t = el.findtext(tag)
    return float(t) if t not in (None, "") else default


class QB:
    def __enter__(self):
        self.rp = win32com.client.Dispatch("QBXMLRP2.RequestProcessor")
        self.rp.OpenConnection2("", APP_NAME, 1)      # 1 = local QuickBooks Desktop
        self.ticket = self.rp.BeginSession("", 2)     # 2 = whatever file is open
        return self

    def __exit__(self, *exc):
        try:
            self.rp.EndSession(self.ticket)
        finally:
            self.rp.CloseConnection()

    def query(self, rq: str, inner: str = "", attrs: str = "") -> ET.Element:
        if not rq.endswith("QueryRq"):
            raise ValueError(f"Read-only helper: {rq} is not a query")
        resp = self.rp.ProcessRequest(self.ticket, _wrap(f"<{rq}{attrs}>{inner}</{rq}>"))
        rs = ET.fromstring(resp).find("./QBXMLMsgsRs/*")
        if rs.get("statusCode") not in ("0", "1"):   # 1 = no matching records
            raise RuntimeError(f"QuickBooks error {rs.get('statusCode')}: {rs.get('statusMessage')}")
        return rs

    def query_all(self, rq: str, inner: str = "", page: int = 200):
        """Yield every *Ret element, paging with the SDK iterator."""
        rs = self.query(rq, f"<MaxReturned>{page}</MaxReturned>{inner}", ' iterator="Start"')
        while True:
            yield from (e for e in rs if e.tag.endswith("Ret"))
            if int(rs.get("iteratorRemainingCount") or 0) == 0:
                break
            rs = self.query(rq, f"<MaxReturned>{page}</MaxReturned>{inner}",
                            f' iterator="Continue" iteratorID="{rs.get("iteratorID")}"')
