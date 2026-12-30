#!/usr/bin/env python3
"""Temporary inspection: dump schedule-related content from nova.bg/schedule."""
import re
import urllib.request

URL = "https://nova.bg/schedule"

def main():
    req = urllib.request.Request(URL, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        html = r.read().decode("utf-8", errors="replace")
    # find all script tags
    for m in re.finditer(r'<script[^>]*>(.*?)</script>', html, re.DOTALL):
        body = m.group(1)
        if 'schedule' in body.lower() or 'ajax' in body.lower() or 'fetch' in body.lower() or 'getJSON' in body.lower() or 'json' in body.lower():
            print("--- script (len %d) ---" % len(body))
            print(body[:10000])
    # find program-like content
    for m in re.finditer(r'(program|schedule-list|timetable|hour|start|end)', html, re.IGNORECASE):
        pass
    # print lines containing 'program' or 'hour' or 'time'
    for i, line in enumerate(html.splitlines()):
        if 'program' in line.lower() or 'hour' in line.lower() or 'time' in line.lower():
            print(i, line[:400])

if __name__ == "__main__":
    main()
