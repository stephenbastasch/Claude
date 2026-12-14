@echo off
rem Copy QuickBooks Desktop data into qb_data\quickbooks.sqlite (read-only on the QuickBooks side).
rem QuickBooks must be open on this PC with the company file loaded.
cd /d "C:\Users\steve\AppData\Local\Programs\Python\Python311\Claude"
set PYTHONIOENCODING=utf-8
"C:\Users\steve\AppData\Local\Programs\Python\Python311\python.exe" qb_sync.py %* >> qb_data\qb_sync_run.log 2>&1
