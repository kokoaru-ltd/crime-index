"""data/cases.csv と data/courts.csv から data/cases.json と data/courts.json を作る（公開時に生成。コミットしない）。"""
import csv
import json
from pathlib import Path

DATA = Path(__file__).resolve().parent.parent / 'data'


def rows(name):
    with (DATA / name).open(encoding='utf-8-sig', newline='') as f:
        return list(csv.DictReader(f))


def number(v):
    try:
        return float(v) if v not in ('', None) else None
    except ValueError:
        return None


def write(name, items):
    (DATA / name).write_text(json.dumps({'items': items}, ensure_ascii=False, separators=(',', ':')), encoding='utf-8')
    print(name, len(items))


write('cases.json', [{**r, 'years': number(r.get('years'))} for r in rows('cases.csv')])
write('courts.json', rows('courts.csv'))
