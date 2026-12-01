"""国内の犯罪関連報道リンク（GDELT DOC API）と警察庁指定重要指名手配（警察庁サイト）を取り込む。

出力: data/news.json, data/news.csv, data/wanted.json
GitHub Actions から定期実行する想定。追加ライブラリ不要（Python 3.10+）。
報道: URL・見出し（氏名を伏せ字化）・媒体・都道府県・トピック・検知日時のみ。記事本文・写真は保存しない（著作権）。
手配: 警察庁ページの掲載内容を毎回まるごと置き換える（解除・逮捕で消えた人を残さない）。写真は保存しない。
"""
import csv, html, json, os, re, time, urllib.error, urllib.parse, urllib.request
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / 'data'
JSON_PATH, CSV_PATH = DATA / 'news.json', DATA / 'news.csv'
KEEP_DAYS = int(os.getenv('CI_KEEP_DAYS', '365'))   # これより古いリンクは捨てる
MAX_ITEMS = int(os.getenv('CI_MAX_ITEMS', '5000'))  # リポジトリ肥大化防止
FIELDS = ['url', 'source_url', 'image', 'description', 'title', 'nationality', 'publisher', 'pref', 'topic', 'detected_at', 'collected_at']
MAX_THUMBS = int(os.getenv('CI_MAX_THUMBS', '250'))  # 1回の実行でサムネイルを調べる件数
THUMB_SECONDS = int(os.getenv('CI_THUMB_SECONDS', '1500'))  # サムネイル取得に使う最長時間（秒）
WANTED_PATH = DATA / 'wanted.json'
NPA_BASE = 'https://www.npa.go.jp/bureau/criminal/wanted/'
UA = {'User-Agent': 'CrimeIndexSourceDiscovery/1.1 (+https://github.com/kokoaru-ltd/crime-index)'}

PREFS = ('北海道 青森県 岩手県 宮城県 秋田県 山形県 福島県 茨城県 栃木県 群馬県 埼玉県 千葉県 東京都 神奈川県 新潟県 富山県 石川県 '
         '福井県 山梨県 長野県 岐阜県 静岡県 愛知県 三重県 滋賀県 京都府 大阪府 兵庫県 奈良県 和歌山県 鳥取県 島根県 岡山県 広島県 '
         '山口県 徳島県 香川県 愛媛県 高知県 福岡県 佐賀県 長崎県 熊本県 大分県 宮崎県 鹿児島県 沖縄県').split()
CITIES = {'札幌': '北海道', '旭川': '北海道', '函館': '北海道', '仙台': '宮城県', 'さいたま': '埼玉県', '横浜': '神奈川県',
          '川崎': '神奈川県', '相模原': '神奈川県', '名古屋': '愛知県', '浜松': '静岡県', '神戸': '兵庫県', '姫路': '兵庫県',
          '堺市': '大阪府', '北九州': '福岡県', '那覇': '沖縄県', '警視庁': '東京都', '大阪府警': '大阪府'}
NAME = r'[一-龥々〆ヵヶァ-ヴー・Ａ-Ｚａ-ｚ]{2,12}'


def clean_title(t):
    """GDELT が日本語見出しに挟む空白と、末尾の「 | 媒体名」を除く。"""
    t = html.unescape(str(t or '')).strip()
    t = re.split(r'\s*[|｜]\s*', t)[0]                      # 「｜媒体名」以降を除く
    t = re.sub(r'\s[：:]\s[^：:]{1,30}$', '', t)             # 「 ： 紀伊民報AGARA」形式
    t = re.sub(r'\s-\s[^-]{1,30}$', '', t)                   # 「 - 媒体名」形式
    t = re.sub(r'\s*([「」『』（）()、。／・！？：…“”])\s*', r'\1', t)  # GDELT が約物の前後に入れる空白だけ除く
    return re.sub(r'\s+', ' ', t).strip()[:200]


CRIME_NOUN = re.compile(r'詐欺|傷害|殺人|窃盗|強盗|暴行|放火|横領|背任|収賄|贈賄|監禁|脅迫|恐喝|わいせつ|覚醒剤|大麻|麻薬|'
                        r'違反|未遂|致死|遺棄|侵入|運転|逃走|誘拐|偽造|損壊|妨害|業務|過失|性交|盗撮|銃刀|不正|器物|公然|名誉|特殊')


def mask_names(t):
    """被害者など「〇〇さん」と敬称付きで書かれた氏名だけ伏せる（掲載基準: 被害者の氏名は収録しない）。
    被疑者・被告の氏名は報道の見出しのまま表示する。罪名の語（「詐欺」等）は伏せない。"""
    def sub(m):
        return m.group(0) if CRIME_NOUN.search(m.group(0)) else '（氏名略）'
    return re.sub(rf'{NAME}(?=(さん|ちゃん|くん))', sub, t)


NATIONS = ('中国|韓国|北朝鮮|台湾|ベトナム|フィリピン|タイ|インドネシア|マレーシア|シンガポール|カンボジア|ミャンマー|ラオス|モンゴル|'
           'インド|ネパール|スリランカ|バングラデシュ|パキスタン|アフガニスタン|イラン|イラク|トルコ|ロシア|ウクライナ|ウズベキスタン|'
           'ブラジル|ペルー|コロンビア|ボリビア|アルゼンチン|チリ|メキシコ|米国|アメリカ|カナダ|英国|イギリス|フランス|ドイツ|イタリア|'
           'スペイン|ナイジェリア|ガーナ|ケニア|エジプト|オーストラリア|ニュージーランド|外国|無')


def detect_nationality(t):
    """見出しに「〇〇籍」と書かれている場合だけ国籍を取り出す（推定はしない）。"""
    m = re.search(rf'({NATIONS})(?:国)?籍', t or '')
    return m.group(1) + '籍' if m else ''



# 見出しにこれらが無ければ犯罪報道とみなさない／娯楽・広告系は除外
CRIME_WORDS = ('逮捕', '容疑', '被告', '判決', '起訴', '送検', '懲役', '拘禁刑', '求刑', '公判', '初公判', '殺人', '殺害',
               '強盗', '窃盗', '詐欺', '放火', '横領', '背任', '贈賄', '収賄', '傷害', '暴行', '死体遺棄', 'ひき逃げ',
               '不正アクセス', 'ランサム', '特殊詐欺', '指名手配', '捜査本部', '家宅捜索', '書類送検', '供述', '被害届')
EXCLUDE_WORDS = ('映画', 'ドラマ', 'ティザー', '予告編', '朗読', '舞台', '小説', 'アニメ', 'ゲーム', '新ムービー', '出演',
                 '放送', 'ORICON', 'プレスリリース', 'PR TIMES', '番組', 'ミステリー', '主演', '上映', '映画館', '字幕',
                 '配信', '最終回', '話題作', 'Lemino', 'TVer', 'U-NEXT', 'Netflix', '犯人役', 'キャスト',
                 # 国外の事件（国内の犯罪に限定）
                 'ＡＦＰ', 'AFP', 'ロイター', '聯合', '新華社', 'Chosunbiz', '中央日報', '朝鮮日報', 'ハンギョレ', 'KOREA WAVE',
                 'WoW!Korea', 'CNN', 'BBC', '韓国・', '米国・', '中国・', '台湾・', 'ロシア・', '北朝鮮', 'イラン', 'ウクライナ',
                 '米・', '英・', '仏・', '独・', '豪・', 'ニューヨーク', 'ソウル', '北京', '上海', '香港')


FOREIGN = re.compile(r'(韓国|中国|米国|アメリカ|台湾|ロシア|ベトナム|タイ|フィリピン|インド|英国|フランス|ドイツ|ブラジル|メキシコ)'
                     r'(?!籍|人)[：:、・の]|^(韓国|中国|米国|台湾)(?!籍|人)|Vietnam\.vn|BigGo|韓国歌手|大統領')


def is_foreign(text):
    return bool(FOREIGN.search(text))


def is_crime_news(raw, title):
    return any(w in title for w in CRIME_WORDS) and not any(w in raw for w in EXCLUDE_WORDS) and not is_foreign(raw)


def detect_pref(t):
    for p in PREFS:
        base = p if p == '北海道' else p[:-1]
        if (p == '京都府' and re.search(r'(?<!東)京都', t)) or (p != '京都府' and base in t):
            return p
    return next((v for k, v in CITIES.items() if k in t), '')

TOPICS = {
    '殺人・重大暴力': '(murder OR homicide)',
    '詐欺': '(fraud OR scam)',
    '強盗・窃盗': '(robbery OR theft)',
    '放火': '(arson OR "arson attack")',
    'サイバー犯罪': '(ransomware OR cybercrime)',
    '横領・汚職': '(embezzlement OR bribery)',
    '性犯罪': '("sexual assault" OR rape OR molestation OR indecent)',
    '薬物': '(drugs OR narcotics OR stimulants OR cannabis)',
    '傷害・暴行': '(assault OR stabbing OR injured)',
    '逮捕・起訴': '(arrested OR indicted OR sentenced)',
}
# 実在の報道機関だけに限定（詐欺サイト・まとめサイトへのリンクを載せないため）
DOMAINS = ('nhk.or.jp', 'asahi.com', 'mainichi.jp', 'yomiuri.co.jp', 'sankei.com', 'jiji.com', 'kyodonews.jp',
           '47news.jp', 'newsdig.tbs.co.jp', 'news.tv-asahi.co.jp', 'ntv.co.jp', 'fnn.jp', 'tv-tokyo.co.jp',
           'tokyo-np.co.jp', 'nikkei.com', 'nippon.com', 'japantimes.co.jp', 'hokkaido-np.co.jp', 'kahoku.news',
           'chunichi.co.jp', 'kobe-np.co.jp', 'nishinippon.co.jp', 'shikoku-np.co.jp', 'ryukyushimpo.jp',
           'okinawatimes.co.jp', 'sanyonews.jp', 'shinmai.co.jp', 'at-s.com', 'agara.co.jp',
           '373news.com', 'toonippo.co.jp', 'sakigake.jp', 'iwate-np.co.jp', 'niigata-nippo.co.jp',
           'kyoto-np.co.jp', 'chugoku-np.co.jp', 'nagasaki-np.co.jp', 'kumanichi.com', 'miyanichi.co.jp')


def now():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def normalize(a, topic):
    u = urllib.parse.urlsplit(str(a.get('url', '')))
    host = (u.hostname or '').lower()
    if u.scheme not in ('https', 'http') or u.username or u.password:
        return None
    if not any(host == d or host.endswith('.' + d) for d in DOMAINS):
        return None
    q = urllib.parse.urlencode([(k, v) for k, v in urllib.parse.parse_qsl(u.query)
                                if not k.lower().startswith('utm_') and k.lower() not in ('fbclid', 'gclid')])
    url = urllib.parse.urlunsplit((u.scheme, u.netloc, u.path, q, ''))
    try:
        dt = datetime.strptime(str(a.get('seendate', '')), '%Y%m%dT%H%M%SZ').replace(tzinfo=timezone.utc).isoformat()
    except ValueError:
        dt = ''
    raw = str(a.get('title') or '')
    title = mask_names(clean_title(raw))
    if not is_crime_news(raw, title):
        return None
    img = str(a.get('socialimage') or '')
    return {'url': url, 'source_url': url, 'image': img if img.startswith('https://') else '', 'title': title,
            'nationality': detect_nationality(title), 'publisher': host, 'pref': detect_pref(title), 'topic': topic,
            'detected_at': dt, 'collected_at': now()}


def fetch(topic, query):
    qs = urllib.parse.urlencode({'query': query + ' sourcecountry:japan sourcelang:japanese', 'mode': 'artlist',
                                 'format': 'json', 'maxrecords': 100, 'timespan': '1week', 'sort': 'datedesc'})
    req = urllib.request.Request('https://api.gdeltproject.org/api/v2/doc/doc?' + qs, headers=UA)
    for attempt in range(3):  # GDELT は混雑時に接続を切るので間隔を空けて再試行
        try:
            with urllib.request.urlopen(req, timeout=40) as res:
                data = json.loads(res.read().decode('utf-8', 'replace') or '{}')
            break
        except urllib.error.HTTPError:  # 429 等のアクセス制限は待たずに次へ
            raise
        except OSError:
            if attempt == 2:
                raise
            time.sleep(20 * (attempt + 1))
    if not data:  # 該当記事なし
        return []
    if not isinstance(data.get('articles'), list):
        raise ValueError('Unexpected API response')
    return [r for a in data['articles'] if isinstance(a, dict) and (r := normalize(a, topic))]


GNEWS_QUERIES = ['逮捕', '起訴', '判決', '殺人', '強盗', '詐欺 逮捕', '性的暴行 逮捕', '不同意性交', '放火', '覚醒剤 逮捕',
                 '傷害 逮捕', 'ひき逃げ', '指名手配', '再逮捕',
                 # 件数の少ない分類を厚くする
                 '不同意わいせつ 逮捕', '盗撮 逮捕', '痴漢 逮捕', '児童ポルノ 逮捕', '強制性交 判決', '性犯罪 起訴',
                 '不正アクセス 逮捕', 'ランサムウェア 逮捕', 'サイバー攻撃 逮捕', 'フィッシング 逮捕', '不正指令電磁的記録 逮捕',
                 '電子計算機使用詐欺 逮捕', 'SNS 詐欺 逮捕', '特殊詐欺 受け子 逮捕', '横領 逮捕', '大麻 逮捕', '危険運転 逮捕']


# 報道機関の RSS（元記事への直リンク・画像付きのものが多い。Google を経由しないので転送先の解決が不要）
FEEDS = [
    ('Yahoo!ニュース', 'https://news.yahoo.co.jp/rss/topics/domestic.xml'),
    ('Yahoo!ニュース', 'https://news.yahoo.co.jp/rss/categories/domestic.xml'),
    ('NHKニュース', 'https://www.nhk.or.jp/rss/news/cat1.xml'),
    ('朝日新聞', 'https://www.asahi.com/rss/asahi/national.rdf'),
    ('毎日新聞', 'https://mainichi.jp/rss/etc/mainichi-flash.rss'),
    ('産経ニュース', 'https://www.sankei.com/arc/outboundfeeds/rss/?outputType=xml'),
    ('TBS NEWS DIG', 'https://newsdig.tbs.co.jp/list/feed/rss'),
    ('時事通信', 'https://www.jiji.com/rss/ranking.rdf'),
    ('47NEWS', 'https://www.47news.jp/rss/47news/national.xml'),
    ('FNNプライムオンライン', 'https://www.fnn.jp/rss'),
]
NS_MEDIA = '{http://search.yahoo.com/mrss/}'


def fetch_feed(publisher, url):
    """RSS 2.0 / RSS 1.0(RDF) / Atom を読み、犯罪報道だけを返す。"""
    root = ET.fromstring(get_text(url).encode('utf-8'))
    out = []
    for it in root.iter():
        tag = it.tag.rsplit('}', 1)[-1]
        if tag not in ('item', 'entry'):
            continue
        kids = {c.tag.rsplit('}', 1)[-1]: c for c in it}
        raw = (kids['title'].text or '') if 'title' in kids else ''
        link = ''
        if 'link' in kids:
            link = (kids['link'].text or kids['link'].get('href') or '').strip()
        when = ''
        for k in ('pubDate', 'date', 'updated', 'published'):
            if k in kids and kids[k].text:
                try:
                    when = (parsedate_to_datetime(kids[k].text) if k == 'pubDate' else
                            datetime.fromisoformat(kids[k].text.strip().replace('Z', '+00:00'))).astimezone(timezone.utc).isoformat()
                except (TypeError, ValueError):
                    pass
                break
        image = ''
        for c in it:
            t = c.tag
            if t in (NS_MEDIA + 'thumbnail', NS_MEDIA + 'content') or (t.endswith('enclosure') and (c.get('type') or '').startswith('image')):
                image = c.get('url') or ''
                if image:
                    break
        title = mask_names(clean_title(raw))
        if not title or not link.startswith('https://') or not is_crime_news(raw + ' ' + publisher, title):
            continue
        out.append({'url': link, 'source_url': link, 'image': image if image.startswith('https://') else '', 'title': title,
                    'nationality': detect_nationality(title), 'publisher': publisher, 'pref': detect_pref(title),
                    'topic': gnews_topic(title), 'detected_at': when or now(), 'collected_at': now()})
    return out


def gnews_topic(title):
    for k, v in (('殺人', '殺人・重大暴力'), ('殺害', '殺人・重大暴力'), ('不同意', '性犯罪'), ('わいせつ', '性犯罪'), ('性的', '性犯罪'),
                 ('強盗', '強盗・窃盗'), ('窃盗', '強盗・窃盗'), ('詐欺', '詐欺'), ('放火', '放火'), ('覚醒剤', '薬物'), ('大麻', '薬物'),
                 ('傷害', '傷害・暴行'), ('暴行', '傷害・暴行'), ('横領', '横領・汚職'), ('収賄', '横領・汚職')):
        if k in title:
            return v
    return '逮捕・起訴'


def fetch_gnews(query, when='when:2d'):
    """Google ニュース RSS（検索）から直近2日の見出し・リンク・媒体名を取得。本文・画像は取得しない。"""
    url = 'https://news.google.com/rss/search?' + urllib.parse.urlencode({'q': query + ' ' + when, 'hl': 'ja', 'gl': 'JP', 'ceid': 'JP:ja'})
    for attempt in range(3):
        try:
            body = get_text(url)
            root = ET.fromstring(body)
            break
        except (OSError, ET.ParseError):  # 混雑・ボット判定時は待って再試行
            if attempt == 2:
                raise
            time.sleep(30 * (attempt + 1))
    out = []
    for it in root.iter('item'):
        src = it.find('source')
        name = (src.text or '').strip() if src is not None else ''
        host = urllib.parse.urlsplit(src.get('url', '') if src is not None else '').hostname or ''
        raw = it.findtext('title') or ''
        if name and raw.endswith(' - ' + name):
            raw = raw[: -len(name) - 3]
        title = mask_names(clean_title(raw))
        link = it.findtext('link') or ''
        if not title or not is_crime_news(raw + ' ' + name, title) or urllib.parse.urlsplit(link).scheme != 'https':
            continue
        try:
            dt = parsedate_to_datetime(it.findtext('pubDate')).astimezone(timezone.utc).isoformat()
        except (TypeError, ValueError):
            dt = ''
        out.append({'url': link, 'title': title, 'nationality': detect_nationality(title), 'publisher': name or host, 'pref': detect_pref(title),
                    'topic': gnews_topic(title), 'detected_at': dt, 'collected_at': now()})
    return out


def get_text(url):
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=30) as res:
        return res.read().decode('utf-8', 'replace')


def strip_tags(x):
    return re.sub(r'\s+', ' ', html.unescape(re.sub(r'<[^>]+>', ' ', x))).strip()


def parse_wanted(page, source):
    """警察庁「重要指名手配被疑者」ページの <section><h2>氏名（年齢）</h2>…</section> を読み取る。"""
    out = []
    for h2, body in re.findall(r'<h2>(.*?)</h2>(.*?)</section>', page, re.S):
        name = strip_tags(h2)
        age = re.search(r'（(\d+)歳）', name)
        if not age:
            continue
        p = re.search(r'<p>(.*?)</p>', body, re.S)
        lines = [strip_tags(x) for x in re.split(r'<br\s*/?>', p.group(1))] if p else []
        links = [(urllib.parse.urljoin(source, h), strip_tags(t)) for h, t in re.findall(r'<a [^>]*href="([^"]+)"[^>]*>(.*?)</a>', body, re.S)]
        links = [(h, t) for h, t in links if urllib.parse.urlsplit(h).scheme in ('http', 'https')]
        img = re.search(r'<img[^>]*src="([^"]+)"', body)
        photo = urllib.parse.urljoin(source, img.group(1)) if img else ''
        if urllib.parse.urlsplit(photo).hostname != 'www.npa.go.jp':  # 警察庁が掲載する写真だけ（直リンク表示）
            photo = ''
        out.append({'name': name[:age.start()].strip(), 'age': int(age.group(1)), 'photo': photo,
                    'features': ' '.join(l for l in lines[:-1] if l)[:100], 'charges': (lines[-1] if lines else '')[:100],
                    'agency': re.sub(r'[（(].*', '', links[0][1]).strip() if links else '',
                    'url': links[0][0] if links else source, 'source': source})
    return out


def refresh_wanted():
    """一覧ページから「重要指名手配被疑者」のページを辿る。1件も読めなければ既存ファイルを残す。"""
    index = get_text(NPA_BASE)
    pages = sorted({urllib.parse.urljoin(NPA_BASE, h) for h in re.findall(r'href="([^"]*jyuyo\d+\.html)"', index)})
    people = []
    for u in pages:
        time.sleep(2)
        people += parse_wanted(get_text(u), u)
    if not people:
        raise ValueError('no entries parsed')
    WANTED_PATH.write_text(json.dumps({'checked_at': now(), 'source': NPA_BASE, 'items': people}, ensure_ascii=False, indent=0), encoding='utf-8')
    return len(people)


def og_description(page):
    """記事が共有用に用意している説明文（og:description / description）。160字まで。"""
    for pat in (r'<meta[^>]+(?:property|name)=["\'](?:og:description|twitter:description|description)["\'][^>]*content=["\']([^"\']+)',
                r'<meta[^>]+content=["\']([^"\']+)["\'][^>]*(?:property|name)=["\'](?:og:description|twitter:description|description)["\']'):
        m = re.search(pat, page)
        if m:
            d = re.sub(r'\s+', ' ', html.unescape(m.group(1))).strip()
            return d[:160] + ('…' if len(d) > 160 else '')
    return ''


def og_image(page, base):
    """記事ページの共有用画像（og:image / twitter:image）の URL。画像そのものは保存しない。"""
    for pat in (r'<meta[^>]+(?:property|name)=["\'](?:og:image|twitter:image)(?::url)?["\'][^>]*content=["\']([^"\']+)',
                r'<meta[^>]+content=["\']([^"\']+)["\'][^>]*(?:property|name)=["\'](?:og:image|twitter:image)["\']'):
        m = re.search(pat, page)
        if m:
            u = urllib.parse.urljoin(base, html.unescape(m.group(1)).strip())
            return u if u.startswith('https://') else ''
    return ''


def decode_gnews(url):
    """Google ニュースの転送 URL から元記事の URL を求める。失敗時は空文字。"""
    aid = urllib.parse.urlsplit(url).path.rstrip('/').split('/')[-1]
    page = get_text('https://news.google.com/articles/' + aid)
    sg = re.search(r'data-n-a-sg="([^"]+)"', page)
    ts = re.search(r'data-n-a-ts="([^"]+)"', page)
    if not (sg and ts):
        return ''
    payload = ['garturlreq', [['X', 'X', ['X', 'X'], None, None, 1, 1, 'US:en', None, 1, None, None, None, None, None, 0, 1],
                              'X', 'X', 1, [1, 1, 1], 1, 1, None, 0, 0, None, 0], aid, int(ts.group(1)), sg.group(1)]
    body = urllib.parse.urlencode({'f.req': json.dumps([[['Fbv4je', json.dumps(payload), None, 'generic']]])}).encode()
    req = urllib.request.Request('https://news.google.com/_/DotsSplashUi/data/batchexecute', data=body,
                                 headers={**UA, 'Content-Type': 'application/x-www-form-urlencoded;charset=UTF-8'})
    with urllib.request.urlopen(req, timeout=30) as r:
        res = r.read().decode('utf-8', 'replace')
    m = re.search(r'garturlres\\",\\"(https?://[^"\\]+)', res)
    return m.group(1) if m else ''


def add_thumbnails(items):
    """元記事 URL と共有用画像 URL を調べる。通信の失敗は最大3回まで再試行し、確定した記事だけ確認済みにする。"""
    todo = sorted((r for r in items.values() if not r.get('thumb_checked') and r.get('thumb_fail', 0) < 3),
                  key=lambda r: (bool(r.get('source_url')), r.get('detected_at') or ''), reverse=True)[:MAX_THUMBS]
    stat = {'decoded': 0, 'decode_fail': 0, 'og_found': 0, 'og_none': 0, 'fetch_fail': 0}
    deadline = time.time() + THUMB_SECONDS
    for r in todo:
        if time.time() > deadline:
            break
        try:
            src = r.get('source_url') or ''
            if not src and urllib.parse.urlsplit(r['url']).hostname == 'news.google.com':
                src = decode_gnews(r['url'])
                time.sleep(2)
                if not src:
                    raise ValueError('decode failed')
                stat['decoded'] += 1
            r['source_url'] = src or r.get('source_url') or ''
        except Exception:
            r['thumb_fail'] = r.get('thumb_fail', 0) + 1
            stat['decode_fail'] += 1
            continue
        if r.get('image'):
            r['thumb_checked'] = now()
            continue
        try:
            page = get_text(src)[:400000]
            r['image'] = og_image(page, src)
            r['description'] = mask_names(og_description(page))
            r['thumb_checked'] = now()  # 取得できた（画像が無い記事も確定）
            stat['og_found' if r['image'] else 'og_none'] += 1
            time.sleep(1)
        except Exception:
            r['thumb_fail'] = r.get('thumb_fail', 0) + 1
            stat['fetch_fail'] += 1
    print(f'::notice title=thumbnails::tried={len(todo)} {stat}')
    return len(todo), stat['og_found']


def load_existing():
    if not JSON_PATH.exists():
        return {}
    try:
        return {i['url']: i for i in json.loads(JSON_PATH.read_text(encoding='utf-8')).get('items', [])}
    except (ValueError, KeyError, TypeError):
        return {}


def main():
    items, errors, success = load_existing(), [], 0
    seen_titles = {r.get('title') for r in items.values()}
    feed_stat = {}
    for publisher, url in FEEDS:  # 報道機関の RSS（直リンク）
        try:
            rows = fetch_feed(publisher, url)
            added = 0
            for r in rows:
                if r['url'] not in items and r['title'] not in seen_titles:
                    items[r['url']] = r
                    seen_titles.add(r['title'])
                    added += 1
            feed_stat[url.split('/')[2]] = f'{len(rows)}件/新規{added}'
            success += 1
        except Exception as e:
            feed_stat[url.split('/')[2]] = type(e).__name__
        time.sleep(1)
    print(f'::notice title=feeds::{feed_stat}')
    for i, q in enumerate(GNEWS_QUERIES):
        if i:
            time.sleep(5)
        try:
            for r in fetch_gnews(q):
                old = items.get(r['url'])
                if old is not None:  # 既存は見出し・国籍だけ更新（初回検知日時やサムネイルは保持）
                    old['title'], old['nationality'] = r['title'], r['nationality']
                    old['pref'] = r['pref'] or old.get('pref', '')
                elif r['title'] not in seen_titles:  # 同じ見出しの重複を除く
                    items[r['url']] = r
                    seen_titles.add(r['title'])
            success += 1
        except Exception as e:
            errors.append(f'GoogleNews {q}: {type(e).__name__}')
    for r in list(items.values()):  # 伏せ字・除外ルールを改善したら既存分にも再適用
        r['title'] = mask_names(r.get('title', ''))
        r.setdefault('pref', detect_pref(r['title']))
        r['nationality'] = detect_nationality(r['title'])
        if any(w in r['title'] + ' ' + r.get('publisher', '') for w in EXCLUDE_WORDS) or is_foreign(r['title'] + ' ' + r.get('publisher', '')):
            del items[r['url']]
    before = len(items)
    for i, (topic, query) in enumerate(TOPICS.items()):
        if i:
            time.sleep(10)  # GDELT は 5 秒に 1 回を超えるアクセスを制限する
        try:
            for r in fetch(topic, query):
                old = items.setdefault(r['url'], r)  # 既存は初回検知日時を保持し、見出し・国籍だけ更新
                old['title'], old['nationality'] = r['title'], r['nationality']
            success += 1
        except Exception as e:  # 1トピック失敗しても他は続行
            errors.append(f'{topic}: {type(e).__name__}')

    checked, found = add_thumbnails(items)
    print(f'thumbnails checked={checked} found={found}')
    cutoff = (datetime.now(timezone.utc) - timedelta(days=KEEP_DAYS)).isoformat()
    key = lambda r: r.get('detected_at') or r.get('collected_at') or ''
    rows = sorted((r for r in items.values() if key(r) >= cutoff), key=key, reverse=True)[:MAX_ITEMS]

    status = {'last_attempt': now(), 'successful_queries': str(success), 'error': ' / '.join(errors)}
    if success:
        status['last_success'] = now()
    else:  # 全滅時は前回成功時刻を引き継ぐ
        try:
            status['last_success'] = json.loads(JSON_PATH.read_text(encoding='utf-8'))['status'].get('last_success', '')
        except Exception:
            pass

    DATA.mkdir(exist_ok=True)
    JSON_PATH.write_text(json.dumps({'items': rows, 'status': status}, ensure_ascii=False, indent=0), encoding='utf-8')
    with CSV_PATH.open('w', newline='', encoding='utf-8-sig') as f:  # Excel で文字化けしないよう BOM 付き
        w = csv.DictWriter(f, fieldnames=FIELDS, extrasaction='ignore')
        w.writeheader()
        w.writerows(rows)
    print(f'queries ok={success}/{len(TOPICS)} items {before} -> {len(rows)} errors={errors or "none"}')
    try:
        print('wanted entries', refresh_wanted())
    except Exception as e:
        print('wanted failed', type(e).__name__, e)
        success = 0 if not success else success
    return 0 if success else 1


if __name__ == '__main__':
    raise SystemExit(main())
