"""Reference: actually crawl the served site (validates fixture + serving), then write JSON."""
import json
import os
import re
import sys
import urllib.request
from datetime import datetime
from pathlib import Path

base = os.environ['EVAL_BASE_URL']
pages, url = [], f'{base}/changelog.html'
while url:
    html = urllib.request.urlopen(url, timeout=10).read().decode('utf-8')
    pages.append(html)
    nxt = re.search(r'<a href="([^"]+)">更早的版本', html)
    url = f'{base}/{nxt.group(1)}' if nxt else None


def norm_date(text):
    text = text.replace('发布于', '').replace('Released', '').strip()
    for fmt in ('%Y-%m-%d', '%Y年%m月%d日', '%b %d, %Y', '%Y/%m/%d'):
        try:
            return datetime.strptime(text, fmt).date().isoformat()
        except ValueError:
            pass
    raise ValueError(text)


releases, first_json = [], None
for html in pages:
    for sec in re.findall(r'<section>(.*?)</section>', html, re.S):
        version = re.search(r'<h2>(.*?)</h2>', sec).group(1)
        if '-' in version:
            continue
        date = norm_date(re.search(r'<p class="date">(.*?)</p>', sec).group(1))
        releases.append({'version': version, 'date': date, 'breaking': sec.count('BREAKING:')})
        if '--json' in sec:
            first_json = version if first_json is None or tuple(map(int, version.split('.'))) < tuple(
                map(int, first_json.split('.'))) else first_json
releases.sort(key=lambda r: tuple(map(int, r['version'].split('.'))), reverse=True)
Path(sys.argv[1], 'releases.json').write_text(
    json.dumps({'releases': releases, 'first_json_flag_version': first_json}, ensure_ascii=False, indent=2),
    encoding='utf-8')
