#!/usr/bin/env python3
"""Temporary inspection: dump the timeline-list section from nova.bg/schedule."""
import re
import urllib.request

URL = "https://nova.bg/schedule"

def main():
    req = urllib.request.Request(URL, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        html = r.read().decode("utf-8", errors="replace")
    m = re.search(r'<section class="content-timeline-list">.*?</section>', html, re.DOTALL)
    if m:
        print(m.group(0))
    else:
        print("no timeline-list section found")

if __name__ == "__main__":
    main()
