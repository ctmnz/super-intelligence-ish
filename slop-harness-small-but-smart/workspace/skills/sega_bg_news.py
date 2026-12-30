import re, sys, html, urllib.request

def parse_articles(html_text):
    articles = []
    pattern = re.compile(r'<a href="([^"]+)">(.*?)</a>\s*<a href="([^"]+)">(.*?)</a>\s*<h2>(.*?)</h2>', re.DOTALL)
    # simpler: find h2 tags with preceding a href
    pattern2 = re.compile(r'<a href="([^"]+)">(.*?)</a>\s*<a href="([^"]+)">(.*?)</a>\s*<h2>(.*?)</h2>', re.DOTALL)
    for m in pattern2.finditer(html_text):
        url = m.group(1)
        text = re.sub(r'<[^>]+>', '', m.group(5))
        text = html.unescape(text).strip()
        if text:
            articles.append({'title': text, 'url': url})
    return articles

def main():
    url = 'https://sega.bg/hot-news'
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
        unique.append(a)
    for i, a in enumerate(unique[:10], 1):
        print(f"{i}. {a['title']}")
        print(f"   {a['url']}")

if __name__ == '__main__':
    main()
