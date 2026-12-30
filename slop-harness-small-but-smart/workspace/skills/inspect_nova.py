#!/usr/bin/env python3
"""Temporary inspection script: fetch nova.bg/schedule and dump JS references."""
import httpx

URL = "https://nova.bg/schedule"

def main():
    r = httpx.get(URL, timeout=30, follow_redirects=True)
    print("status:", r.status_code)
    print("url:", r.url)
    print("len:", len(r.text))
    # print any ivt.php references
    import re
    for m in re.finditer(r'ivt\.php[^"\']*', r.text):
        print("ivt:", m.group(0))
    # print script tags
    for m in re.finditer(r'<script[^>]*>(.*?)</script>', r.text, re.DOTALL):
        body = m.group(1)
        if 'ivt' in body or 'schedule' in body.lower() or 'ip=' in body:
            print("--- script ---")
            print(body[:5000])

if __name__ == "__main__":
    main()
