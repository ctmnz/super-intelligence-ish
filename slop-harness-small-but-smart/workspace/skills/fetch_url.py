#!/usr/bin/env python3
"""Fetch a URL and return its content (or a summary).

Uses only the standard library (urllib).

Usage:
    python fetch_url.py <url> [--max-chars N] [--headlines N]

Output: URL, TITLE, top headlines (article links), then truncated text content.
"""
import argparse
import re
from html.parser import HTMLParser
from urllib.request import urlopen, Request
from urllib.error import URLError


class Extractor(HTMLParser):
    def __init__(self):
        super().__init__()
        self.text = []
        self.title = []
        self.links = []
        self.headlines = []
        self.in_title = False
        self.current_a_href = None
        self.current_a_text = []

    def handle_starttag(self, tag, attrs):
        if tag == 'title':
            self.in_title = True
        elif tag == 'a':
            self.current_a_href = None
            self.current_a_text = []
            for k, v in attrs:
                if k == 'href':
                    self.current_a_href = v
        elif tag in ('h1', 'h2', 'h3'):
            self.text.append('\n' + tag.upper() + ': ')

    def handle_endtag(self, tag):
        if tag == 'title':
            self.in_title = False
        elif tag == 'a':
            text = ' '.join(self.current_a_text).strip()
            if self.current_a_href and text:
                self.links.append(self.current_a_href)
                # Headline candidates: article links with a title-like text.
                if '/a/' in self.current_a_href and len(text) > 15:
                    self.headlines.append((text, self.current_a_href))
            self.current_a_href = None
            self.current_a_text = []

    def handle_data(self, data):
        if self.in_title:
            self.title.append(data.strip())
        else:
            if self.current_a_href is not None:
                self.current_a_text.append(data.strip())
            elif data.strip():
                self.text.append(data.strip())


def fetch_html(url):
    req = Request(url, headers={'User-Agent': 'Mozilla/5.0'})
    with urlopen(req, timeout=30) as r:
        return r.read().decode('utf-8', errors='replace')


def main():
    p = argparse.ArgumentParser(description='Fetch a URL and return its title, top headlines, and text content.')
    p.add_argument('url')
    p.add_argument('--max-chars', type=int, default=20000)
    p.add_argument('--headlines', type=int, default=10, help='Number of top headlines to show (default: 10).')
    args = p.parse_args()
    try:
        html = fetch_html(args.url)
    except URLError as e:
        print('ERROR:', e)
        return
    parser = Extractor()
    parser.feed(html)
    title = ' '.join(parser.title)
    text = ' '.join(parser.text)
    text = re.sub(r'\s+', ' ', text)
    # Deduplicate headlines, keep order.
    seen = set()
    headlines = []
    for h, url in parser.headlines:
        if h not in seen:
            seen.add(h)
            headlines.append((h, url))
    print('URL:', args.url)
    print('TITLE:', title)
    print('TOP HEADLINES:')
    for h, url in headlines[:args.headlines]:
        print('- ' + h)
    print('---')
    print(text[:args.max_chars])


if __name__ == '__main__':
    main()
