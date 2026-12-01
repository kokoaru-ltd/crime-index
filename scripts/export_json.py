"""公開時に data/ へ取り込み用 JSON を生成する（コミットしない）。
cases.json / news-latest.json（新しい200件）/ courts-latest.json（新しい400件）。"""
import csv
import json
from pathlib import Path

DATA = Path(__file__).resolve().parent.parent / 'data'


def number(v):
    try:
        return float(v) if v not in ('', None) else None
    except ValueError:
        return None


def write(name, items):
    (DATA / name).write_text(json.dumps({'items': items}, ensure_ascii=False, separators=(',', ':')), encoding='utf-8')
    print(name, len(items))


with (DATA / 'cases.csv').open(encoding='utf-8-sig', newline='') as f:
    write('cases.json', [{**r, 'years': number(r.get('years'))} for r in csv.DictReader(f)])
with (DATA / 'courts.csv').open(encoding='utf-8-sig', newline='') as f:
    write('courts-latest.json', list(csv.DictReader(f))[:400])
news = json.loads((DATA / 'news.json').read_text(encoding='utf-8')).get('items', [])
write('news-latest.json', news[:200])
