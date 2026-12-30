import httpx, re

r = httpx.get("https://bnt.bg/program/bnt1", timeout=20, follow_redirects=True)
html = r.text
active_tab = re.search(r'data-tab="(\d{8})"[^>]*active', html)
print("active tab:", active_tab.group() if active_tab else None)

# find tab holder
for m in re.finditer(r'tab-holder-(\d{8})', html):
    print(m.group())

# find the active tab holder
active_tab = active_tab.group(1) if active_tab else None
print("active_tab:", active_tab)

# find the section for the active tab
start = html.find(f'tab-holder-{active_tab}')
print("start:", start)
next_tab = html.find('tab-holder-', start + 1)
print("next_tab:", next_tab)
section = html[start:next_tab] if next_tab != -1 else html[start:]

blocks = re.findall(r'<a[^>]*class="program-box[^"]*"[^>]*>.*?</a>', section, re.DOTALL)
print("blocks:", len(blocks))
for b in blocks[:5]:
    print("---")
    print(re.sub(r'<[^>]+>', ' ', b).strip()[:200])
