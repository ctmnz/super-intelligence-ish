import re, sys, html, urllib.request

def parse_page(html_text):
    # extract sections
    sections = []
    for m in re.finditer(r'<h2 id="([^"]+)">([^<]+)</h2>', html_text):
        sections.append((m.group(2), m.group(1)))
    # extract list items per section
    results = []
    for name, sid in sections:
        # find section content between this h2 and next h2
        start = html_text.find(f'<h2 id="{sid}">')
        end = html_text.find('<h2 id=', start + 10)
        if end == -1:
            end = len(html_text)
        content = html_text[start:end]
        items = []
        for m in re.finditer(r'<li id="[^"]+">(.*?)</li>', content, re.DOTALL):
            text = re.sub(r'<[^>]+>', '', m.group(1))
            text = html.unescape(text).strip()
            if text:
                items.append(text)
        results.append({'section': name, 'items': items})
    return results

def main():
    url = 'https://en.wikipedia.org/wiki/Daniel'
    req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = resp.read().decode('utf-8', errors='replace')
    for s in parse_page(data):
        print(f"\n## {s['section']}")
        for item in s['items']:
            print(f"- {item}")

if __name__ == '__main__':
    main()
