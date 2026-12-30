import re, sys, html, urllib.request

def strip_tags(s):
    s = re.sub(r'data-mw="[^"]*"', '', s)
    s = re.sub(r'<[^>]+>', '', s)
    s = html.unescape(s)
    s = re.sub(r'\{\{[^}]*\}\}', '', s)
    s = re.sub(r'\s+', ' ', s).strip()
    return s

def parse_page(html_text):
    body_start = html_text.find('<div id="mw-content-text"')
    first_h2 = html_text.find('<h2 id="', body_start)
    intro_html = html_text[body_start:first_h2] if first_h2 != -1 else ''
    intro_text = ' '.join(strip_tags(p) for p in re.findall(r'<p id="[^"]+">(.*?)</p>', intro_html, re.DOTALL))
    sections = []
    for m in re.finditer(r'<h2 id="([^"]+)">([^<]+)</h2>', html_text):
        sid, name = m.group(1), m.group(2)
        start = m.start()
        end = html_text.find('<h2 id=', start + 10)
        if end == -1:
            end = len(html_text)
        content = html_text[start:end]
        items = []
        for m2 in re.finditer(r'<li id="[^"]+">(.*?)</li>', content, re.DOTALL):
            text = strip_tags(m2.group(1))
            if text:
                items.append(text)
        for m2 in re.finditer(r'<p id="[^"]+">(.*?)</p>', content, re.DOTALL):
            text = strip_tags(m2.group(1))
            if text:
                items.append(text)
        sections.append({'section': name, 'items': items})
    return intro_text, sections

def main():
    title = sys.argv[1] if len(sys.argv) > 1 else 'Albert_Einstein'
    url = f'https://en.wikipedia.org/wiki/{title}'
    req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = resp.read().decode('utf-8', errors='replace')
    intro, sections = parse_page(data)
    print('\n## Intro')
    print(intro[:1500])
    for s in sections:
        if not s['items']:
            continue
        print(f"\n## {s['section']}")
        for item in s['items'][:8]:
            print(f"- {item[:300]}")

if __name__ == '__main__':
    main()
