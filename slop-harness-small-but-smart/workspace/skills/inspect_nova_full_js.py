#!/usr/bin/env python3
"""Temporary inspection: dump full schedule.js."""
import urllib.request

URL = "https://nstatic.nova.bg/files/nova/js/schedule.js?v=229"

def main():
    req = urllib.request.Request(URL, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        body = r.read().decode("utf-8", errors="replace")
    print(body)

if __name__ == "__main__":
    main()
