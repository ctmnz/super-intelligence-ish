import urllib.request, re, sys

def fetch(url):
    req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
    return urllib.request.urlopen(req, timeout=30).read().decode('utf-8', errors='replace')

for url in ['https://www.sinoptik.bg/search?q=Sliven', 'https://www.sinoptik.bg/sliven-bulgaria']:
    try:
        html = fetch(url)
        for m in re.finditer(r'href="([^"]*sliven[^"]*)"', html, re.IGNORECASE):
            print(url, '->', m.group(1))
    except Exception as e:
        print(url, 'ERROR', e)
