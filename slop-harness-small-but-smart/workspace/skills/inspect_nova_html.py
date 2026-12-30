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
    # find data- attributes or JSON-like blobs
    for m in re.finditer(r'(data-[^>]*|json|schedule-list|program)', html, re.IGNORECASE):
        pass
    # print lines containing 'schedule' with more context
    for i, line in enumerate(html.splitlines()):
        if 'schedule' in line.lower() and ('program' in line.lower() or 'ajax' in line.lower() or 'json' in line.lower() or 'url' in line.lower()):
            print(i, line[:400])

if __name__ == "__main__":
    main()
