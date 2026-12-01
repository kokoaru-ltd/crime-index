# CRIME INDEX / Japan

日本の刑事事件報道・判決記録・公的指名手配へのリンク集（非公式・無料公開）。
**GitHub Pages（表示）＋ GitHub Actions（定期収集）＋ Cloudflare Worker（問い合わせ受付）**。すべて無料枠。

```
index.html                       サイト本体（スマホ対応）
data/cases.csv                   事件・判決（人が確認して追記）
data/news.json / news.csv        最新報道（自動。見出しの氏名は伏せ字）
data/wanted.json                 警察庁指定重要指名手配（自動。毎回まるごと置換）
scripts/collect.py               収集スクリプト（GDELT DOC API ＋ 警察庁サイト）
.github/workflows/collect-and-deploy.yml   6時間ごとに収集→コミット→Pages 公開
worker/                          問い合わせフォームの受付（Cloudflare Workers + D1 + Turnstile）
```

## 1. サイト公開（GitHub）

1. Public リポジトリ `kokoaru-ltd/crime-index` に push
2. Settings → Pages → Source を **GitHub Actions**
3. Actions → collect-and-deploy → **Run workflow**
4. `https://kokoaru-ltd.github.io/crime-index/`

## 2. 問い合わせフォーム（Cloudflare・無料）

```
cd worker
npx wrangler login
npx wrangler d1 create crime-index-contact      # 出力の database_id を wrangler.toml に貼る
npx wrangler d1 execute crime-index-contact --remote --file=schema.sql
npx wrangler secret put TURNSTILE_SECRET        # 下記で発行したシークレットキー
npx wrangler secret put IP_SALT                 # 適当な長いランダム文字列
npx wrangler secret put DISCORD_WEBHOOK_URL     # 任意（新着通知。本文は送らない）
npx wrangler deploy                             # https://crime-index-contact.<アカウント>.workers.dev
```

Turnstile: Cloudflare ダッシュボード → Turnstile → サイトを追加（ドメイン `kokoaru-ltd.github.io`、モード Managed）。
発行された **サイトキー** と Worker の URL を `index.html` 先頭の `CONFIG` に書く:

```js
const CONFIG={contactEndpoint:'https://crime-index-contact.xxxx.workers.dev/contact',turnstileSiteKey:'0x4AAAA...'};
```

届いた問い合わせの確認: Cloudflare ダッシュボード → D1 → crime-index-contact → Console で
`SELECT * FROM messages ORDER BY created_at DESC;`（180日で自動削除）

### スパム・詐欺対策
- Turnstile（サーバー側で検証、action・ホスト名まで照合）
- 送信元を Pages のドメインのみに限定（CORS / Origin 検査）
- ハニーポット欄・入力時間チェック（bot には成功を装い保存しない）
- 同一 IP 1時間3件・1日10件、全体で1日200件まで（IP はハッシュ化して保存）
- 本文の URL は2個まで、文字数・メール形式検証
- 送信者への自動返信なし（スパム中継に使われない）
- サイト上で「費用は一切請求しない／運営を名乗る金銭要求は詐欺／本人確認書類やパスワードを書かない」を明示
- ページに CSP を設定（許可外のスクリプト・送信先を遮断）
- 自動収集するリンクは実在の報道機関ドメインに限定（詐欺・まとめサイトを載せない）

## 3. 事件を追加する

GitHub で `data/cases.csv` を開き、鉛筆アイコンで1行追記してコミット。

| 列 | 内容 |
|---|---|
| date | 報道・資料日 `YYYY-MM-DD` |
| pref | 都道府県 |
| cat | `homicide` `robbery` `fraud` `embezzle` `cyber` `arson` `other` |
| title / desc | 自分の言葉で書いた見出し・要約（記事本文のコピー禁止） |
| media / url | 媒体名・原典 URL |
| sentence / years | 表示用の刑・状況、並べ替え用の年数（無期・不明は空欄） |
| status | `judgment`（判決）または `pending`（求刑・事件報道） |

## 自動収集の範囲
- 報道: GDELT から見出し・URL・媒体・日時。犯罪語を含まない記事（ドラマ・映画など）は除外。見出しの「〇〇容疑者」「〇〇さん」等は「（氏名略）」に置換（機械処理のため漏れはあり得る）。**記事本文・写真は取り込まない**（著作権）。
- 手配: 警察庁「警察庁指定重要指名手配被疑者」ページから氏名・年齢・罪名・手配警察・公式リンク。写真は転載せず公式へリンク。7日以上更新できないときは表示を止める。

## ローカル確認
```
python -m http.server 8000
python scripts/collect.py
```

## ライセンス
コード（index.html・scripts・worker）は Apache License 2.0。報道見出し・警察庁の掲載情報など収集データの権利は各情報源に帰属します。
