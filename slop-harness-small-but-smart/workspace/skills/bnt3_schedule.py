#!/usr/bin/env python3
"""Fetch the BNT 3 (БНТ 3) program schedule for the next N hours.

Reads the schedule embedded in https://bnt.bg/program/bnt3 (HTML).
Outputs a JSON array of programs with start/end times (Europe/Sofia local time).

Usage:
    python bnt3_schedule.py [--hours 6]

Output: JSON array printed to stdout.
"""
import argparse
import json
import re
import sys
from datetime import datetime
from urllib.request import urlopen
from urllib.error import URLError

URL = "https://bnt.bg/program/bnt3"


def fetch_html():
    with urlopen(URL, timeout=30) as r:
        return r.read().decode("utf-8", errors="replace")


def parse_schedule(html):
    # Find the active tab holder (the one marked active).
    active_tab = None
    m = re.search(r'data-tab="(\d{8})"[^>]*active', html)
    if m:
        active_tab = m.group(1)

    if active_tab:
        tab_start = html.find(f'tab-holder-{active_tab}')
        if tab_start != -1:
            next_tab = html.find('tab-holder-', tab_start + 1)
            section = html[tab_start:next_tab] if next_tab != -1 else html[tab_start:]
        else:
            section = html
    else:
        section = html

    blocks = re.findall(r'<a[^>]*class="program-box[^"]*"[^>]*>.*?</a>', section, re.DOTALL)
    programs = []
    for b in blocks:
        hour = re.search(r'<span class="hour">([^<]+)</span>', b)
        name = re.search(r'<span class="name">([^<]+)</span>', b)
        typ = re.search(r'<span class="type">([^<]+)</span>', b)
        if not hour or not name:
            continue
        programs.append({
            "start": hour.group(1).strip(),
            "name": name.group(1).strip(),
            "type": typ.group(1).strip() if typ else "",
        })
    return programs


def parse_time(s):
    h, m = s.split(":")
    return int(h) * 60 + int(m)


def main():
    parser = argparse.ArgumentParser(description="Fetch BNT 3 program schedule for the next N hours.")
    parser.add_argument("--hours", type=int, default=6, help="Number of hours ahead to show (default: 6).")
    args = parser.parse_args()

    html = fetch_html()
    programs = parse_schedule(html)
    if not programs:
        print("[]")
        return

    try:
        from zoneinfo import ZoneInfo
        now = datetime.now(ZoneInfo("Europe/Sofia"))
    except Exception:
        now = datetime.now()

    current_minutes = now.hour * 60 + now.minute

    # Sort programs by start time (they may be listed in any order).
    programs = sorted(programs, key=lambda p: parse_time(p["start"]))

    # Find the program currently airing: the last program whose start is
    # at or before the current time. If none, use the first program.
    start_idx = 0
    for i, p in enumerate(programs):
        if parse_time(p["start"]) <= current_minutes:
            start_idx = i

    # Build the result list with end times from the next program's start.
    result = []
    for i, p in enumerate(programs):
        end = programs[i + 1]["start"] if i + 1 < len(programs) else ""
        result.append({
            "start": p["start"],
            "end": end,
            "name": p["name"],
            "type": p["type"],
        })

    # Filter to the window [current_time, current_time + hours].
    # Use elapsed-time comparison to handle wrap-around past midnight.
    window_end_minutes = args.hours * 60
    filtered = []
    for i, p in enumerate(result):
        start_minutes = parse_time(p["start"])
        elapsed = (start_minutes - current_minutes) % 1440
        # The currently airing program started before now; treat its elapsed
        # time as negative (it is always within the window).
        if i == start_idx:
            elapsed = start_minutes - current_minutes
        if elapsed <= window_end_minutes:
            filtered.append(p)

    print(json.dumps(filtered, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
