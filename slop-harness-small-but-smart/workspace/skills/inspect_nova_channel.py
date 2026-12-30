#!/usr/bin/env python3
"""Temporary inspection: fetch the channel-specific schedule URL."""
import re
import urllib.request

URL = "https://nova.bg/schedule/index/0/2026/12/29/"

def main():
    req = urllib.request.Request(URL, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        html = r.read().decode("utf-8", errors="replace")
    print("len:", len(html))
    m = re.search(r'<section class="content-timeline-list">.*?</section>', html, re.DOTALL)
    if m:
        print(m.group(0))
    else:
        print("no timeline-list section found")

if __name__ == "__main__":
    main()
