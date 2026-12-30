#!/usr/bin/env python3
"""Temporary inspection: fetch schedule.js and grep for API endpoints."""
import re
import urllib.request

URL = "https://nstatic.nova.bg/files/nova/js/schedule.js?v=229"

def main():
    req = urllib.request.Request(URL, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        body = r.read().decode("utf-8", errors="replace")
    print("len:", len(body))
    for m in re.finditer(r'(https?://[^"\'\s]+|/[^"\'\s]+\.php|/[^"\'\s]+\.json|/[^"\'\s]+\.ajax)', body):
        print(m.group(0))
    # print lines containing 'ajax' or 'getJSON' or 'fetch'
    for i, line in enumerate(body.splitlines()):
        if 'ajax' in line.lower() or 'getJSON' in line or 'fetch' in line or 'schedule' in line.lower():
            print(i, line[:400])

if __name__ == "__main__":
    main()
