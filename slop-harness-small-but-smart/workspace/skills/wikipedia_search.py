import re, sys, html, json, urllib.request, urllib.parse

def search(query):
    url = 'https://en.wikipedia.org/w/api.php?action=query&list=search&srsearch=' + urllib.parse.quote(query) + '&srlimit=10&format=json'
    req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = json.loads(resp.read().decode('utf-8'))
    return [(r['title'], re.sub(r'<[^>]+>', '', r['snippet'])) for r in data['query']['search']]

def main():
    query = sys.argv[1] if len(sys.argv) > 1 else 'European football field'
    for title, snippet in search(query):
        print(f'{title}\n  {snippet}\n')

if __name__ == '__main__':
    main()
