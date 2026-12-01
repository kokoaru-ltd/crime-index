"""警察庁の行方不明者情報を data/missing.json に取り込む。
- 各都道府県警察の「行方不明者情報」公式ページへのリンク集（警察庁ページから自動追従）
- 警察庁「行方不明者届受理等の状況」の公式統計（CSV）

個人の氏名・写真は取り込まない（各警察のサイトの転載禁止表記に従い、公式ページへのリンクのみ）。
解析に失敗した場合は既存の data/missing.json を残す。
"""
import csv
import html
import io
import json
import re
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / 'data' / 'missing.json'
BASE = 'https://www.npa.go.jp'
LINKS_PAGE = BASE + '/bureau/safetylife/fumei/index.html'
STATS_PAGE = BASE + '/publications/statistics/safetylife/yukue.html'
UA = {'User-Agent': 'CrimeIndexSourceDiscovery/1.1 (+https://github.com/kokoaru-ltd/crime-index)'}


def get(url):
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=40) as r:
        return r.read()


def strip(x):
    return re.sub(r'\s+', ' ', html.unescape(re.sub(r'<[^>]+>', ' ', x))).strip()


def parse_links(page):
    """管区ごとの都道府県警察の公式ページ。"""
    out = []
    for region, body in re.findall(r'<section>\s*<h2>(.*?)</h2>(.*?)</section>', page, re.S):
        region = strip(region)
        for href, label in re.findall(r'<a [^>]*href="([^"]+)"[^>]*>(.*?)</a>', body, re.S):
            url = urllib.parse.urljoin(LINKS_PAGE, html.unescape(href))
            if urllib.parse.urlsplit(url).scheme in ('http', 'https') and strip(label):
                out.append({'region': region, 'name': strip(label), 'url': url})
    return out


def year_of(label):
    n = int(label.translate(str.maketrans('０１２３４５６７８９', '0123456789')).replace('令和', '').replace('年', ''))
    return 2018 + n


def num(c):
    c = c.replace(',', '').strip()
    return int(c) if re.fullmatch(r'\d+', c) else None


def parse_stats(text):
    rows = list(csv.reader(io.StringIO(text)))
    years, section, data = [], 0, {'total': {}, 'age': [], 'cause': [], 'dementia': None}
    for r in rows:
        first = (r[0] if r else '').strip()
        m = re.match(r'^([１-９])　', first)
        if m:
            section = int(m.group(1).translate(str.maketrans('１２３４５６７８９', '123456789')))
            continue
        if section in (1, 2, 3) and not years and any(c.startswith('令和') for c in r):
            years = [year_of(c) for c in r if c.startswith('令和')]
            continue
        if section not in (1, 2, 3) or not years or len(r) < 6:
            continue
        label = (r[0] or r[1]).strip()
        vals = [num(c) for c in r[5:] if num(c) is not None]
        if not label or label in ('構成比',) or len(vals) < len(years):
            continue
        vals = vals[:len(years)]
        if section == 1 and label in ('男性', '女性', '総数'):
            data['total'][label] = vals
        elif section == 2 and label != '合計':
            data['age'].append([label, vals])
        elif section == 3:
            if label == '認知症':
                data['dementia'] = vals
            elif label != '総数':
                data['cause'].append([label, vals])
    total = data['total'].get('総数')
    if not years or not total or len(data['total']) != 3 or not data['age'] or not data['cause']:
        raise ValueError('statistics layout changed')
    for i in range(len(years)):  # 合計が合わなければ公開しない
        if data['total']['男性'][i] + data['total']['女性'][i] != total[i]:
            raise ValueError('gender total mismatch')
        if sum(v[i] for _, v in data['age']) != total[i]:
            raise ValueError('age total mismatch')
        if sum(v[i] for _, v in data['cause']) != total[i]:
            raise ValueError('cause total mismatch')
    data['years'] = years
    return data


def main():
    links_html = get(LINKS_PAGE).decode('utf-8', 'replace')
    all_links = parse_links(links_html)
    prefs = [x for x in all_links if x['region'] != '関連リンク']
    related = [x for x in all_links if x['region'] == '関連リンク']
    if len(prefs) < 40:
        raise ValueError(f'only {len(prefs)} prefectural links')
    stats_page = get(STATS_PAGE).decode('utf-8', 'replace')
    csv_href = re.search(r'href="([^"]+\.csv)"', stats_page)
    if not csv_href:
        raise ValueError('statistics csv link not found')
    csv_url = urllib.parse.urljoin(STATS_PAGE, csv_href.group(1))
    raw = get(csv_url)
    stats = parse_stats(raw.decode('cp932', 'replace'))
    out = {'checked_at': datetime.now(timezone.utc).isoformat(timespec='seconds'), 'links_source': LINKS_PAGE,
           'stats_source': STATS_PAGE, 'stats_csv': csv_url, 'links': prefs, 'related': related, 'stats': stats}
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=0), encoding='utf-8')
    print(f"missing: links={len(prefs)} related={len(related)} years={stats['years']} total_latest={stats['total']['総数'][-1]}")


if __name__ == '__main__':
    try:
        main()
    except Exception as e:  # 失敗しても既存データを残す
        print('::warning title=missing::', type(e).__name__, e)
        raise SystemExit(1)
