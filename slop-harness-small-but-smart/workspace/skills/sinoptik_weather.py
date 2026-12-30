import re, sys, html, urllib.request

def fetch_page(url):
    req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36'})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return resp.read().decode('utf-8', errors='replace')

def parse_days(html_text):
    days = []
    pattern = re.compile(r'<a href="[^"]*14-days/(\d+)"[^>]*>(.*?)</a>', re.DOTALL)
    for m in pattern.finditer(html_text):
        block = m.group(2)
        day = re.search(r'<span class="wf10dayRightDay">([^<]+)</span>', block)
        date = re.search(r'<span class="wf10dayRightDate">([^<]+)</span>', block)
        img = re.search(r'alt="([^"]+)"', block)
        max_temp = re.search(r'<span class="wf10dayRightTemp"[^>]*>([^<]+)</span>', block)
        min_temp = re.search(r'<span class="wf10dayRightTempLow"[^>]*>([^<]+)</span>', block)
        wind = re.search(r'<span class="wf10dayRightWind"[^>]*>(.*?)</span>', block, re.DOTALL)
        wind_text = re.sub(r'<[^>]+>', '', wind.group(1)) if wind else ''
        wind_text = re.sub(r'\s+', ' ', wind_text).strip()
        rain_prob = re.search(r'<span class="wf10dayRighValue wf10dayRightRainValue">([^<]+)</span>', block)
        values = re.findall(r'<span class="wf10dayRighValue[^"]*">(.*?)</span>', block)
        rain_amount_val = values[1] if len(values) > 1 else ''
        cloud_val = values[3] if len(values) > 3 else ''
        uv_val = values[4] if len(values) > 4 else ''
        sunrise = values[5] if len(values) > 5 else ''
        sunset = values[6] if len(values) > 6 else ''
        day_length = values[7] if len(values) > 7 else ''
        zodiac = values[9] if len(values) > 9 else ''
        daylight = values[10] if len(values) > 10 else ''
        moon_cycle = values[11] if len(values) > 11 else ''
        days.append({
            'day': day.group(1).strip() if day else '',
            'date': date.group(1).strip() if date else '',
            'condition': img.group(1).strip() if img else '',
            'max_temp': max_temp.group(1).strip() if max_temp else '',
            'min_temp': min_temp.group(1).strip() if min_temp else '',
            'wind': wind_text,
            'rain_prob': rain_prob.group(1).strip() if rain_prob else '',
            'rain_amount': rain_amount_val,
            'cloud': cloud_val,
            'uv': uv_val,
            'sunrise': sunrise,
            'sunset': sunset,
            'day_length': day_length,
            'zodiac': zodiac,
            'daylight': daylight,
            'moon_cycle': moon_cycle,
        })
    return days

def main():
    import argparse
    parser = argparse.ArgumentParser(description='Fetch 14-day weather forecast from sinoptik.bg')
    parser.add_argument('url', help='URL of the city page (e.g. https://www.sinoptik.bg/sofia-bulgaria-100727011/14-days)')
    parser.add_argument('--label', default='Sofia, Bulgaria', help='Label to print')
    args = parser.parse_args()
    html_text = fetch_page(args.url)
    days = parse_days(html_text)
    print(f'Sinoptik.bg - 14-day forecast ({args.label})')
    print('=' * 60)
    for d in days:
        if not d['day']:
            continue
        print(f"{d['day']}, {d['date']}")
        print(f"  {d['condition']} | {d['max_temp']} / {d['min_temp']}")
        print(f"  Wind: {d['wind']} | Rain: {d['rain_prob']} ({d['rain_amount']})")
        print(f"  Cloud: {d['cloud']} | UV: {d['uv']} | Sunrise: {d['sunrise']} | Sunset: {d['sunset']}")
        print(f"  Day length: {d['day_length']} | Zodiac: {d['zodiac']} | Daylight: {d['daylight']}")
        print()

if __name__ == '__main__':
    main()
