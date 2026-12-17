"""
Email today's and yesterday's invoiced sales from QuickBooks Desktop.

    python qb_daily_sales.py             # send to TO
    python qb_daily_sales.py --test      # send to the first address only
    python qb_daily_sales.py --dry-run   # print, send nothing

Sales = invoices + sales receipts - credit memos, before sales tax, by transaction date.
Sends from lenexamc@gmail.com; the password comes from the GMAIL_APP_PASSWORD user
environment variable (same as the TSheets hours report). Never stored in this file.
"""
import argparse
import logging
import os
import smtplib
import sys
import winreg
from datetime import date, datetime, timedelta
from email.mime.text import MIMEText

from qb import QB, num

HERE = os.path.dirname(os.path.abspath(__file__))
FROM = "lenexamc@gmail.com"
TO = ["steve@lenexamc.com", "amy@lenexamc.com", "dave@lenexamc.com", "Colette@houseofaccounting.com",
      "katelyn@lenexamc.com", "paul@lenexamc.com", "andrew@lenexamc.com", "clark@lenexamc.com",
      "thomas@lenexamc.com"]
MESSAGE = ("Dear team, this report will come every weekday at 4pm and is actually automated. "
           "It runs off Steve's PC.  He will never turn it off.  It does need the server running, too, "
           "and QuickBooks open on Steve's PC.  "
           "God bless Claude.")

os.makedirs(os.path.join(HERE, "qb_data"), exist_ok=True)
logging.basicConfig(filename=os.path.join(HERE, "qb_data", "daily_sales.log"),
                    level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")


def password():
    pw = os.getenv("GMAIL_APP_PASSWORD")
    if not pw:  # set after this process's parent started
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as k:
                pw = winreg.QueryValueEx(k, "GMAIL_APP_PASSWORD")[0]
        except OSError:
            pw = None
    return pw


def sales(days):
    totals = {d: 0.0 for d in days}
    rng = (f"<TxnDateRangeFilter><FromTxnDate>{min(days)}</FromTxnDate>"
           f"<ToTxnDate>{max(days)}</ToTxnDate></TxnDateRangeFilter>")
    with QB() as qb:
        for kind, sign in (("Invoice", 1), ("SalesReceipt", 1), ("CreditMemo", -1)):
            for e in qb.query(f"{kind}QueryRq", rng).findall(f"{kind}Ret"):
                d = date.fromisoformat(e.findtext("TxnDate"))
                if d in totals:
                    totals[d] += sign * num(e, "Subtotal")
    return totals


def send(to, subject, body):
    pw = password()
    if not pw:
        raise RuntimeError("GMAIL_APP_PASSWORD is not set; email not sent")
    msg = MIMEText(body, "plain")
    msg["From"], msg["To"], msg["Subject"] = FROM, ", ".join(to), subject
    with smtplib.SMTP("smtp.gmail.com", 587, timeout=120) as s:
        s.starttls()
        s.login(FROM, pw)
        s.send_message(msg)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--test", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    today = date.today()
    yday = today - timedelta(days=1)
    to = TO[:1] if a.test else TO
    try:
        t = sales([today, yday])
    except Exception as e:
        logging.exception("QuickBooks query failed")
        if not a.dry_run:  # tell only the owner; don't send wrong or empty numbers
            send(TO[:1], "Daily sales NOT sent - QuickBooks did not answer",
                 f"Is QuickBooks open on your PC with the company file loaded?\n\n{e}")
        raise
    subject = ("TEST - " if a.test else "") + f"Daily sales, {today:%A, %B} {today.day}, {today.year}"
    body = (MESSAGE + "\n\n"
            "Sales (Invoiced)\n" + "-" * 40 + "\n"
            f"Today ({today:%a} {today:%m/%d}): ${t[today]:,.0f}\n"
            f"Yesterday ({yday:%a} {yday:%m/%d}): ${t[yday]:,.0f}\n\n"
            f"From QuickBooks invoices, before sales tax, as of {datetime.now():%I:%M %p}.\n")
    if a.dry_run:
        print(f"To: {', '.join(to)}\nSubject: {subject}\n\n{body}")
        return
    send(to, subject, body)
    logging.info("sent to %s: today %.2f, yesterday %.2f", to, t[today], t[yday])
    print("Email sent to " + ", ".join(to))


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        logging.error("%s", e)
        print(f"FAILED: {e}", file=sys.stderr)
        sys.exit(1)
