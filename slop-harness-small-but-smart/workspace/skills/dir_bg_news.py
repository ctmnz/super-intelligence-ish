import re, sys, html, urllib.request

def parse_articles(html_text):
    articles = []
    pattern = re.compile(r'<div class="text-news list-article[^"]*">(.*?)</div>\s*</div>\s*</div>', re.DOTALL)
    # simpler: find h3 title links
    for m in re.finditer(r'<h3 class="title">\s*<a href="([^"]+)"[^>]*>(.*?)</a>\s*</h3>', html_text, re.DOTALL):
        url = m.group(1)
        title = re.sub(r'<[^>]+>', '', m.group(2))
        title = html.unescape(title).strip()
        # find timestamp after this match
        ts = re.search(r'<span class="timestamp">([^<]+)</span>', html_text[m.end():m.end()+800])
        if not ts:
            continue
        articles.append({'title': title, 'url': url, 'timestamp': ts.group(1).strip()})
    return articles

def main():
    url = 'https://dnes.dir.bg/latest-news'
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
        unique.append(a)
    for i, a in enumerate(unique[:10], 1):
        print(f"{i}. {a['title']}")
        print(f"   {a['timestamp']} | {a['url']}")

if __name__ == '__main__':
    main()
