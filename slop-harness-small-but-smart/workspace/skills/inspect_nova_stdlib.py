#!/usr/bin/env python3
"""Temporary inspection: fetch nova.bg/schedule with stdlib urllib."""
import re
import urllib.request

URL = "https://nova.bg/schedule"

def main():
    req = urllib.request.Request(URL, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            body = r.read()
            print("status:", r.status)
            print("url:", r.url)
            print("len:", len(body))
            html = body.decode("utf-8", errors="replace")
    except Exception as e:
        print("error:", e)
        return
    for m in re.finditer(r'<script[^>]*>(.*?)</script>', html, re.DOTALL):
        body2 = m.group(1)
        if 'ivt' in body2 or 'schedule' in body2.lower() or 'ajax' in body2.lower() or 'fetch' in body2.lower() or 'getJSON' in body2.lower():
            print("--- script (len %d) ---" % len(body2))
            print(body2[:8000])
    for i, line in enumerate(html.splitlines()):
        if 'schedule' in line.lower() or 'program' in line.lower() or 'ivt' in line.lower():
            print(i, line[:300])

if __name__ == "__main__":
    main()
