import re, sys, html, urllib.request

def strip_tags(s):
    s = re.sub(r'data-mw="[^"]*"', '', s)
    s = re.sub(r'<[^>]+>', '', s)
    s = html.unescape(s)
    s = re.sub(r'\{\{[^}]*\}\}', '', s)
    s = re.sub(r'\s+', ' ', s).strip()
    return s

def main():
    url = 'https://en.wikipedia.org/wiki/Special:Random'
    req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
    with urllib.request.urlopen(req, timeout=30) as resp:
        final_url = resp.url
        data = resp.read().decode('utf-8', errors='replace')
    title = final_url.split('/wiki/')[-1].replace('_', ' ')
    body_start = data.find('<div id="mw-content-text"')
    first_h2 = data.find('<h2 id="', body_start)
    intro_html = data[body_start:first_h2] if first_h2 != -1 else ''
    intro_text = ' '.join(strip_tags(p) for p in re.findall(r'<p id="[^"]+">(.*?)</p>', intro_html, re.DOTALL))
    sections = []
    for m in re.finditer(r'<h2 id="([^"]+)">([^<]+)</h2>', data):
        sid, name = m.group(1), m.group(2)
        start = m.start()
        end = data.find('<h2 id=', start + 10)
        if end == -1:
            end = len(data)
        content = data[start:end]
        items = []
        for m2 in re.finditer(r'<p id="[^"]+">(.*?)</p>', content, re.DOTALL):
            text = strip_tags(m2.group(1))
            if text:
                items.append(text)
        for m2 in re.finditer(r'<li id="[^"]+">(.*?)</li>', content, re.DOTALL):
            text = strip_tags(m2.group(1))
            if text:
                items.append(text)
        if items:
            sections.append({'section': name, 'items': items})
    print(f'TITLE: {title}')
    print(f'URL: {final_url}')
    print('\n## Intro')
    print(intro_text[:2000])
    for s in sections[:6]:
        print(f"\n## {s['section']}")
        for item in s['items'][:3]:
            print(f"- {item[:400]}")

if __name__ == '__main__':
    main()
