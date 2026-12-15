@echo off
rem Email today's and yesterday's sales from QuickBooks. Scheduled Monday-Friday at 4 PM.
cd /d "C:\Users\steve\AppData\Local\Programs\Python\Python311\Claude"
set PYTHONIOENCODING=utf-8
"C:\Users\steve\AppData\Local\Programs\Python\Python311\python.exe" qb_daily_sales.py %*
