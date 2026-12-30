import re, sys, html, urllib.request

def parse_articles(html_text):
    articles = []
    # match h2/h3 with link inside article-title or h3 in latest tab
    pattern = re.compile(r'<h[23]>(.*?)</h[23]>', re.DOTALL)
    for m in pattern.finditer(html_text):
        content = m.group(1)
        a = re.search(r'<a href="([^"]+)">(.*?)</a>', content)
        if not a:
            continue
        url = a.group(1)
        text = re.sub(r'<[^>]+>', '', a.group(2))
        text = html.unescape(text).strip()
        # date within next 600 chars
        ts = re.search(r'<span class="article-date">([^<]+)</span>', html_text[m.end():m.end()+600])
        if not ts:
            continue
        articles.append({'title': text, 'url': url, 'timestamp': ts.group(1).strip()})
    return articles

def parse_ts(ts):
    m = re.match(r'(\d+)\.(\d+)\.(\d+) \| (\d+):(\d+)', ts)
    if not m:
        return None
    d, mo, y, h, mi = m.groups()
    return f"{y}-{mo}-{d} {h}:{mi}"

def main():
    url = 'https://www.dnes.bg'
    req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36'})
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = resp.read().decode('utf-8', errors='replace')
    articles = parse_articles(data)
    seen = set()
    unique = []
    for a in articles:
        if a['url'] in seen:
            continue
        seen.add(a['url'])
        ts = parse_ts(a['timestamp'])
        if ts:
            a['sort'] = ts
            unique.append(a)
    unique.sort(key=lambda a: a['sort'], reverse=True)
    for i, a in enumerate(unique[:10], 1):
        print(f"{i}. {a['title']}")
        print(f"   {a['timestamp']} | {a['url']}")

if __name__ == '__main__':
    main()
