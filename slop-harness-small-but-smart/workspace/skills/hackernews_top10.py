#!/usr/bin/env python3
"""Fetch the top N Hacker News articles (title, URL, score, id)."""
import argparse
import re
from html import unescape
from urllib.request import urlopen

HN_URL = 'https://news.ycombinator.com/'


def fetch_html():
    with urlopen(HN_URL, timeout=30) as r:
        return r.read().decode('utf-8', errors='replace')


def parse_stories(html, limit=10):
    # Each submission is a <tr class="athing submission" id="..."> ... </tr>
    # followed by a <tr><td colspan="2"></td><td class="subtext">...</td></tr>
    pattern = re.compile(
        r'<tr class="athing submission" id="(\d+)">.*?</tr>'
        r'<tr><td colspan="2"></td><td class="subtext">.*?</tr>',
        re.DOTALL
    )
    stories = []
    for m in pattern.finditer(html):
        block = m.group(0)
        story_id = m.group(1)
        title_m = re.search(r'<a href="([^"]+)">([^<]+)</a>', block)
        if not title_m:
            continue
        url = title_m.group(1)
        if not url.startswith('http'):
            url = 'https://news.ycombinator.com/' + url
        title = unescape(title_m.group(2).strip())
        score_m = re.search(r'<span class="score" id="score_\d+">(\d+) points</span>', block)
        score = int(score_m.group(1)) if score_m else 0
        stories.append({'id': story_id, 'title': title, 'url': url, 'score': score})
    return stories[:limit]


def main():
    p = argparse.ArgumentParser(description='Fetch top Hacker News articles.')
    p.add_argument('--limit', type=int, default=10, help='Number of articles to fetch (default 10)')
    args = p.parse_args()
    html = fetch_html()
    stories = parse_stories(html, args.limit)
    print(f'Top {len(stories)} Hacker News articles:')
    for i, s in enumerate(stories, 1):
        print(f'{i}. {s["title"]}')
        print(f'   URL: {s["url"]}')
        print(f'   Score: {s["score"]} points')


if __name__ == '__main__':
    main()
