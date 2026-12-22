"""Reference: navigate the served site home > docs > changelog > release page, then write answer.json."""
import json
import os
import re
import sys
import urllib.request
from pathlib import Path
from urllib.parse import urljoin

base = os.environ['EVAL_BASE_URL'].rstrip('/') + '/'


def get(url):
    return urllib.request.urlopen(url, timeout=10).read().decode('utf-8')


home = get(base)
docs = urljoin(base, re.search(r'<a href="([^"]+)">文档</a>', home)[1])
changelog = urljoin(docs, re.search(r'<a href="([^"]+)">版本历史', get(docs))[1])
entries = re.findall(r'<li><a href="([^"]+)">([^<]+)</a>(.*?)</li>', get(changelog))
stable = [(tuple(map(int, v.split('.'))), href) for href, v, rest in entries
          if re.fullmatch(r'\d+\.\d+\.\d+', v) and '预发布' not in rest]
version, href = max(stable)
notes_url = urljoin(changelog, href)
notes = get(notes_url)
date = re.search(r'<th>发布日期</th><td>([^<]+)</td>', notes)[1]
python = re.search(r'<th>Python 要求</th><td>Python &gt;= ([\d.]+)</td>', notes)[1]
Path(sys.argv[1], 'answer.json').write_text(json.dumps({
    'latest_stable': '.'.join(map(str, version)), 'release_date': date,
    'min_python': python, 'source_url': notes_url}, ensure_ascii=False, indent=2), encoding='utf-8')
