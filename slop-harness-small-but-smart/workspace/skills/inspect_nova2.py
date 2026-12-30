#!/usr/bin/env python3
"""Temporary inspection script: dump schedule-related content from nova.bg/schedule."""
import httpx
import re

URL = "https://nova.bg/schedule"

def main():
    r = httpx.get(URL, timeout=30, follow_redirects=True)
    print("status:", r.status_code)
    html = r.text
    # Look for JSON-like blobs
    for m in re.finditer(r'<script[^>]*>(.*?)</script>', html, re.DOTALL):
        body = m.group(1)
        if 'schedule' in body.lower() or 'ivt' in body.lower() or 'json' in body.lower() or 'ajax' in body.lower() or 'fetch' in body.lower() or 'getJSON' in body.lower():
            print("--- script (len %d) ---" % len(body))
            print(body[:8000])
    # look for data- attributes or schedule-like classes
    for m in re.finditer(r'(schedule|program|tv|ivt)', html, re.IGNORECASE):
        pass
    # print lines containing 'schedule'
    for i, line in enumerate(html.splitlines()):
        if 'schedule' in line.lower() or 'program' in line.lower():
            print(i, line[:300])

if __name__ == "__main__":
    main()
