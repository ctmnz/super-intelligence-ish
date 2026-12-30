import re, sys, html, urllib.request

def parse_articles(html_text):
    articles = []
    # match each article block: title h2/h3 with link, then timestamp span
    pattern = re.compile(r'<h[23][^>]*class="title"[^>]*>(.*?)</h[23]>', re.DOTALL)
    for m in pattern.finditer(html_text):
        content = m.group(1)
        a = re.search(r'<a[^>]*href="([^"]+)"', content)
        if not a:
            continue
        url = a.group(1)
        text = re.sub(r'<[^>]+>', '', content)
        text = html.unescape(text).strip()
        # timestamp within next 1500 chars
        ts = re.search(r'<span class="timestamp">([^<]+)</span>', html_text[m.end():m.end()+1500])
        if not ts:
            continue
        articles.append({'title': text, 'url': url, 'timestamp': ts.group(1).strip()})
    return articles

def parse_ts(ts):
    # format: "22:46 | 27.12.26"
    m = re.match(r'(\d+:\d+) \| (\d+\.\d+\.\d+)', ts)
    if not m:
        return None
    time_part, date_part = m.group(1), m.group(2)
    d, mo, y = date_part.split('.')
    return f"{y}-{mo}-{d} {time_part}"

def main():
    url = 'https://dnes.dir.bg'
    req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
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
