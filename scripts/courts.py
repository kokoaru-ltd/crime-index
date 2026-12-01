"""裁判所「裁判例検索」から刑事事件の判決等の一覧を取り込み data/courts.csv を更新する。

判決は著作権の対象外（著作権法13条）。当事者名は裁判所側で記号化済み。
取り込むのは一覧に出る項目（事件番号・事件名・裁判年月日・裁判所・詳細/全文リンク）のみ。

  python scripts/courts.py          # 各事件種別の新しい順 200 件だけ確認（定期実行用）
  python scripts/courts.py --full   # 全件取り込み（初回のみ。数十分かかる）
"""
import csv, html, re, sys, time, urllib.parse, urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / 'data' / 'courts.csv'
BASE = 'https://www.courts.go.jp/hanrei/search1/index.html'
UA = {'User-Agent': 'CrimeIndexSourceDiscovery/1.1 (+https://github.com/kokoaru-ltd/crime-index)'}
PAGE = 200
WAIT = 3  # 秒。公的サイトに負荷をかけない
# 刑事の事件符号（検索フォームの内部 ID: 表示名）
CODES = {'1': 'あ', '2': 'う', '30': 'わ', '111': '刑わ', '112': '合わ', '118': '特わ', '113': '新あ',
         '28': 'れ', '31': 'を', '32': 'を新', '12': 'た'}
FIELDS = ['id', 'date', 'pref', 'cat', 'case_no', 'case_name', 'court', 'result', 'lower_court', 'kind', 'url', 'pdf']

ERA = {'令和': 2018, '平成': 1988, '昭和': 1925}
CITY = {'札幌': '北海道', '函館': '北海道', '旭川': '北海道', '釧路': '北海道', '青森': '青森県', '盛岡': '岩手県',
        '仙台': '宮城県', '秋田': '秋田県', '山形': '山形県', '福島': '福島県', '水戸': '茨城県', '宇都宮': '栃木県',
        '前橋': '群馬県', 'さいたま': '埼玉県', '浦和': '埼玉県', '千葉': '千葉県', '東京': '東京都', '横浜': '神奈川県',
        '新潟': '新潟県', '富山': '富山県', '金沢': '石川県', '福井': '福井県', '甲府': '山梨県', '長野': '長野県',
        '岐阜': '岐阜県', '静岡': '静岡県', '名古屋': '愛知県', '津': '三重県', '大津': '滋賀県', '京都': '京都府',
        '大阪': '大阪府', '神戸': '兵庫県', '奈良': '奈良県', '和歌山': '和歌山県', '鳥取': '鳥取県', '松江': '島根県',
        '岡山': '岡山県', '広島': '広島県', '山口': '山口県', '徳島': '徳島県', '高松': '香川県', '松山': '愛媛県',
        '高知': '高知県', '福岡': '福岡県', '佐賀': '佐賀県', '長崎': '長崎県', '熊本': '熊本県', '大分': '大分県',
        '宮崎': '宮崎県', '鹿児島': '鹿児島県', '那覇': '沖縄県'}


def text(x):
    return re.sub(r'\s+', ' ', html.unescape(re.sub(r'<[^>]+>', ' ', x))).strip()


def to_iso(s):
    m = re.search(r'(令和|平成|昭和)(元|\d+)年(\d+)月(\d+)日', s)
    if not m:
        return ''
    y = ERA[m.group(1)] + (1 if m.group(2) == '元' else int(m.group(2)))
    return f'{y:04d}-{int(m.group(3)):02d}-{int(m.group(4)):02d}'


def court_pref(court):
    if court.startswith('最高裁判所'):
        return ''
    head = re.split(r'地方裁判所|高等裁判所|家庭裁判所|簡易裁判所|支部', court)[0]
    return CITY.get(head, '')


def category(name):
    if '強盗' in name:
        return 'robbery'
    if '殺人' in name or '傷害致死' in name:
        return 'homicide'
    if '放火' in name:
        return 'arson'
    if '詐欺' in name:
        return 'fraud'
    if '横領' in name or '背任' in name:
        return 'embezzle'
    if '窃盗' in name:
        return 'robbery'
    if re.search(r'不正アクセス|不正指令|電子計算機損壊|ウイルス', name):
        return 'cyber'
    if re.search(r'強制性交|強姦|強制わいせつ|不同意性交|不同意わいせつ|準強|児童買春|児童ポルノ|監護者', name):
        return 'sexual'
    if re.search(r'覚醒剤|覚せい剤|大麻|麻薬|向精神薬|あへん|危険ドラッグ', name):
        return 'drugs'
    if re.search(r'道路交通法|過失運転|危険運転|自動車運転|業務上過失', name):
        return 'traffic'
    if re.search(r'傷害|暴行|脅迫|逮捕監禁|監禁', name):
        return 'violence'
    return 'other'


def parse(page):
    rows = []
    for tr in re.findall(r'<tr>\s*<th[^>]*>(.*?)</td>\s*</tr>', page, re.S):
        link = re.search(r'href="\./\.\./(\d+)/(detail\d)/index\.html"[^>]*>([^<]*)</a>', tr)
        ps = [text(p) for p in re.findall(r'<p>(.*?)</p>', tr, re.S)]
        if not link or len(ps) < 2:
            continue
        m = re.match(r'(\S+?\(\S+?\)\S+)\s*(.*)', ps[0])
        case_no, case_name = (m.group(1), m.group(2)) if m else (ps[0], '')
        dm = re.match(r'((?:令和|平成|昭和)\S+日)\s*(.*)', ps[1])
        if not dm:  # 裁判年月日が無い行は掲載しない
            continue
        date, rest = to_iso(dm.group(1)), dm.group(2)
        # 「最高裁判所第二小法廷 判決 破棄自判 仙台高等裁判所 令和5(う)68」→ 裁判所 / 結果 / 原審
        cm = re.match(r'(\S+?(?:裁判所|小法廷|大法廷)(?:\s+\S+支部)?)\s*(.*)', rest)
        court, rest = (cm.group(1), cm.group(2)) if cm else (rest, '')
        bench = re.match(r'(第.小法廷|大法廷)\s*', rest)
        if bench:
            court, rest = court + bench.group(1), rest[bench.end():]
        lm = re.search(r'(\S+(?:裁判所)(?:\s+\S+支部)?)\s*(\S+\(\S+\)\S+)?\s*$', rest)
        lower = lm.group(0).strip() if lm else ''
        result = (rest[:lm.start()] if lm else rest).strip()
        hid = link.group(1)
        case_name = case_name.rstrip('、 ')
        pref = court_pref(court) or (court_pref(lm.group(1)) if lm else '')
        rows.append({'id': hid, 'date': date, 'pref': pref, 'cat': category(case_name),
                     'case_no': case_no, 'case_name': case_name[:200], 'court': court[:60], 'result': result[:40],
                     'lower_court': lower[:80], 'kind': link.group(3).strip(),
                     'url': f'https://www.courts.go.jp/hanrei/{hid}/{link.group(2)}/index.html',
                     'pdf': f'https://www.courts.go.jp/assets/hanrei/hanrei-pdf-{hid}.pdf'})
    total = re.search(r'(\d+)件中', page)
    return rows, int(total.group(1)) if total else 0


def fetch(code, offset):
    q = urllib.parse.urlencode({'filter[jikenCode]': code, 'limit': PAGE, 'offset': offset, 'sort': 1})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(urllib.request.Request(BASE + '?' + q, headers=UA), timeout=60) as r:
                return r.read().decode('utf-8', 'replace')
        except OSError:
            if attempt == 2:
                raise
            time.sleep(30)


def load():
    if not OUT.exists():
        return {}
    with OUT.open(encoding='utf-8-sig', newline='') as f:
        return {r['id']: r for r in csv.DictReader(f)}


def save(items):
    rows = sorted(items.values(), key=lambda r: (r['date'], int(r['id'])), reverse=True)
    OUT.parent.mkdir(exist_ok=True)
    with OUT.open('w', encoding='utf-8-sig', newline='') as f:
        w = csv.DictWriter(f, fieldnames=FIELDS, extrasaction='ignore')
        w.writeheader()
        w.writerows(rows)
    return len(rows)


def main(full):
    items, before, errors = load(), None, []
    before = len(items)
    for code, label in CODES.items():
        offset, total = 0, None
        while True:
            try:
                rows, total = parse(fetch(code, offset))
            except Exception as e:
                errors.append(f'{label}@{offset}: {type(e).__name__}')
                break
            new = sum(r['id'] not in items for r in rows)
            for r in rows:
                items[r['id']] = r
            offset += PAGE
            time.sleep(WAIT)
            # 定期実行では新着が無くなったら次の符号へ
            if not rows or offset >= total or (not full and new == 0) or (not full and offset >= PAGE):
                break
        print(f'({label}) total={total} fetched_to={offset}', flush=True)
        if full:
            save(items)  # 途中で止まっても進捗を残す
    n = save(items)
    print(f'courts {before} -> {n} errors={errors or "none"}')
    return 0 if not errors else 1


if __name__ == '__main__':
    raise SystemExit(main('--full' in sys.argv))
