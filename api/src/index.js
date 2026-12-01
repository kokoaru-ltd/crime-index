// CRIME INDEX データ API / 取り込み / 問い合わせ受付 Worker（Cloudflare Workers + D1）
const DATA_BASE = 'https://kokoaru-ltd.github.io/crime-index/data/';
const BATCH = 80;
const PAGE = 1000;              // /api/news は 1000 件単位で固定（キャッシュを効かせ、読み取り量の水増しを防ぐ）
const MAX_OFFSET = 200000;
const KINDS = new Set(['removal', 'correction', 'other']);
const LIMIT_HOUR = 3, LIMIT_DAY = 10, LIMIT_GLOBAL_DAY = 200, MIN_FILL_MS = 4000;

const SECURITY_HEADERS = {
  'X-Content-Type-Options': 'nosniff',
  'Referrer-Policy': 'no-referrer',
  'X-Frame-Options': 'DENY',
  'Content-Security-Policy': "default-src 'none'; frame-ancestors 'none'",
};
const json = (body, status = 200, origin = '', maxAge = 0) =>
  new Response(JSON.stringify(body), {
    status,
    headers: {
      'Content-Type': 'application/json; charset=utf-8',
      'Cache-Control': maxAge ? `public, max-age=${maxAge}` : 'no-store',
      ...SECURITY_HEADERS,
      ...(origin ? { 'Access-Control-Allow-Origin': origin } : {}),
    },
  });

const nul = v => (v === undefined || v === null || v === '' ? null : String(v));
const isoNow = (offsetMs = 0) => new Date(Date.now() + offsetMs).toISOString().replace('T', ' ').slice(0, 19);
const clean = (v, max) => String(v ?? '').replace(/[\u0000-\u0008\u000B\u000C\u000E-\u001F\u007F]/g, '').trim().slice(0, max);
const isHttpUrl = s => { try { return ['http:', 'https:'].includes(new URL(s).protocol); } catch { return false; } };

async function sha256hex(s) {
  const b = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(s));
  return [...new Uint8Array(b)].map(x => x.toString(16).padStart(2, '0')).join('');
}
async function sameSecret(a, b) {
  const h = async s => new Uint8Array(await crypto.subtle.digest('SHA-256', new TextEncoder().encode(s)));
  return crypto.subtle.timingSafeEqual(await h(a), await h(b));
}
async function authorized(request, secret) {
  const auth = request.headers.get('Authorization') || '';
  return !!secret && auth.startsWith('Bearer ') && (await sameSecret(auth.slice(7), secret));
}
function newId() {
  const a = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789', r = crypto.getRandomValues(new Uint8Array(10));
  return [...r].map(x => a[x % a.length]).join('');
}

// ---------- 読み出し ----------
async function readNews(offset, env) {
  const r = await env.DB.prepare(
    `SELECT url, source_url, image, description, title, nationality, publisher, pref, topic, detected_at, collected_at
       FROM news ORDER BY detected_at DESC LIMIT ? OFFSET ?`
  ).bind(PAGE, offset).all();
  return r.results;
}
async function readWanted(env) {
  const r = await env.DB.prepare(
    'SELECT name, age, photo, features, charges, agency, url, source, last_seen FROM wanted WHERE active = 1 ORDER BY name'
  ).all();
  return { items: r.results };
}
async function readStats(env) {
  const out = {};
  for (const t of ['news', 'courts', 'cases', 'wanted', 'messages']) {
    out[t] = (await env.DB.prepare(`SELECT COUNT(*) AS n FROM ${t}`).first()).n;
  }
  out.recent_ingest = (await env.DB.prepare(
    'SELECT ran_at, source, ok, rows_affected, error FROM ingest_log ORDER BY id DESC LIMIT 8').all()).results;
  return out;
}

// ---------- 問い合わせ（スパム・詐欺対策つき） ----------
export function validate(d) {
  const kind = clean(d.kind, 20), message = clean(d.message, 2001), target = clean(d.target, 501), email = clean(d.email, 201);
  if (!KINDS.has(kind)) return { error: '種別を選んでください。' };
  if (message.length < 10 || message.length > 2000) return { error: '内容は10〜2000字で入力してください。' };
  if ((message.match(/https?:\/\//gi) || []).length > 2) return { error: '本文のURLは2つまでにしてください。' };
  if (target && (target.length > 500 || !isHttpUrl(target))) return { error: '対象URLを確認してください。' };
  if (email && (email.length > 200 || !/^[^\s@<>()]+@[^\s@<>()]+\.[^\s@<>()]+$/.test(email))) return { error: 'メールアドレスを確認してください。' };
  if (d.agree !== 'on' && d.agree !== true) return { error: '同意にチェックしてください。' };
  return { kind, message, target, email };
}

async function verifyTurnstile(env, token, ip) {
  if (!env.TURNSTILE_SECRET || !token) return false;
  const body = new FormData();
  body.append('secret', env.TURNSTILE_SECRET);
  body.append('response', token);
  if (ip) body.append('remoteip', ip);
  const r = await fetch('https://challenges.cloudflare.com/turnstile/v0/siteverify', { method: 'POST', body });
  const j = await r.json().catch(() => ({}));
  if (!j.success) return false;
  if (j.action && j.action !== 'contact') return false;
  if (env.ALLOWED_HOSTNAME && j.hostname !== env.ALLOWED_HOSTNAME) return false;
  return true;
}

async function handleContact(request, env, site) {
  if (request.headers.get('Origin') !== site) return json({ error: 'forbidden' }, 403);
  if (!(request.headers.get('Content-Type') || '').includes('application/json')) return json({ error: '不正なリクエストです。' }, 415, site);
  const raw = await request.text();
  if (raw.length > 8000) return json({ error: '内容が長すぎます。' }, 413, site);
  let d;
  try { d = JSON.parse(raw); } catch { return json({ error: '不正なリクエストです。' }, 400, site); }
  if (!d || typeof d !== 'object') return json({ error: '不正なリクエストです。' }, 400, site);
  // bot らしきもの（隠し欄に入力・速すぎる送信）は成功を装い、保存しない
  if (clean(d.website, 200) || !(Number(d.elapsed) >= MIN_FILL_MS)) return json({ ok: true, id: newId() }, 200, site);
  const v = validate(d);
  if (v.error) return json({ error: v.error }, 400, site);
  const ip = request.headers.get('CF-Connecting-IP') || '';
  if (!(await verifyTurnstile(env, clean(d.token, 2048), ip))) {
    return json({ error: '確認に失敗しました。ページを再読み込みしてやり直してください。' }, 403, site);
  }
  const ipHash = await sha256hex(ip + '|' + (env.IP_SALT || ''));  // 生の IP は保存しない
  const c = await env.DB.prepare(
    `SELECT SUM(created_at > ?1 AND ip_hash = ?3) AS h, SUM(ip_hash = ?3) AS d, COUNT(*) AS g FROM messages WHERE created_at > ?2`
  ).bind(isoNow(-3600e3), isoNow(-86400e3), ipHash).first();
  if ((c?.h || 0) >= LIMIT_HOUR || (c?.d || 0) >= LIMIT_DAY) return json({ error: '送信回数の上限に達しました。時間をおいてお試しください。' }, 429, site);
  if ((c?.g || 0) >= LIMIT_GLOBAL_DAY) return json({ error: '現在受付を一時停止しています。時間をおいてお試しください。' }, 503, site);
  const id = newId();
  await env.DB.prepare(
    'INSERT INTO messages (id, created_at, kind, target, message, email, ip_hash, user_agent, status) VALUES (?1,?2,?3,?4,?5,?6,?7,?8,?9)'
  ).bind(id, isoNow(), v.kind, v.target || null, v.message, v.email || null, ipHash,
    clean(request.headers.get('User-Agent'), 200), 'new').run();
  return json({ ok: true, id }, 200, site);
}

// ---------- サムネイル・説明文の補完（元記事の共有用画像と説明文を読む。元記事 URL は収集側で解決済みのもの） ----------
const ENRICH_PER_RUN = 25;  // 1回の実行で調べる件数（無料枠の外部アクセス50回・CPU時間に収める）
async function headOf(url, maxBytes = 65536) {
  const r = await fetch(url, { headers: { 'User-Agent': 'Mozilla/5.0 (compatible; CrimeIndexBot/1.0)' }, redirect: 'follow', cf: { cacheTtl: 0 } });
  if (!r.ok || !r.body) throw new Error('HTTP ' + r.status);
  const reader = r.body.getReader(); const chunks = []; let n = 0;
  while (n < maxBytes) { const { done, value } = await reader.read(); if (done) break; chunks.push(value); n += value.length; }
  reader.cancel().catch(() => {});
  const buf = new Uint8Array(Math.min(n, maxBytes)); let o = 0;
  for (const c of chunks) { const part = c.subarray(0, Math.min(c.length, buf.length - o)); buf.set(part, o); o += part.length; if (o >= buf.length) break; }
  return { html: new TextDecoder().decode(buf), url: r.url };
}
const unesc = s => s.replace(/&amp;/g, '&').replace(/&quot;/g, '"').replace(/&#39;|&#x27;/g, "'").replace(/&lt;/g, '<').replace(/&gt;/g, '>');
function meta(html, names) {
  for (const n of names) {
    const a = new RegExp(`<meta[^>]+(?:property|name)=["']${n}["'][^>]*content=["']([^"']+)`, 'i').exec(html)
      || new RegExp(`<meta[^>]+content=["']([^"']+)["'][^>]*(?:property|name)=["']${n}["']`, 'i').exec(html);
    if (a) return unesc(a[1]).trim();
  }
  return '';
}
function maskVictims(t) {  // 説明文中の「〇〇さん」（被害者など）を伏せる。罪名の語は残す
  return t.replace(/[一-龥々〆ヵヶァ-ヴー・Ａ-Ｚａ-ｚ]{2,12}(?=(さん|ちゃん|くん))/g,
    m => /詐欺|傷害|殺人|窃盗|強盗|暴行|放火|横領|違反|未遂|致死|遺棄|侵入|運転|業務|過失|性交|盗撮|特殊/.test(m) ? m : '（氏名略）');
}
async function enrich(env) {
  const rows = (await env.DB.prepare(
    `SELECT url, source_url FROM news WHERE image IS NULL AND source_url LIKE 'https://%' AND COALESCE(thumb_tries, 0) < 3
     ORDER BY detected_at DESC LIMIT ?`).bind(ENRICH_PER_RUN).all()).results;
  const st = { tried: rows.length, image: 0, no_image: 0, fetch_fail: 0 };
  for (const row of rows) {
    let src = row.source_url || '', image = null, desc = null;
    try {
      if (src && src.startsWith('https://')) {
        const { html, url: finalUrl } = await headOf(src);
        const img = meta(html, ['og:image', 'og:image:url', 'twitter:image']);
        if (img) { const u = new URL(img, finalUrl); if (u.protocol === 'https:') image = u.href; }
        const d = meta(html, ['og:description', 'twitter:description', 'description']).replace(/\s+/g, ' ');
        if (d) desc = maskVictims(d.length > 160 ? d.slice(0, 160) + '…' : d);
        st[image ? 'image' : 'no_image']++;
      }
    } catch (e) { st.fetch_fail++; (st.errors ??= []).length < 3 && st.errors.push(String(e.message || e).slice(0, 80)); }
    await env.DB.prepare(
      `UPDATE news SET source_url = COALESCE(?2, source_url), image = COALESCE(?3, image), description = COALESCE(?4, description),
         thumb_tries = COALESCE(thumb_tries, 0) + 1 WHERE url = ?1`).bind(row.url, src || null, image, desc).run();
  }
  return st;
}

// ---------- 取り込み（公開サイトの JSON → D1。削除はしないので履歴が貯まる） ----------
async function getJson(path) {
  const r = await fetch(DATA_BASE + path, { headers: { 'User-Agent': 'crime-index-ingest' } });
  if (!r.ok) throw new Error(`HTTP ${r.status} for ${path}`);
  return r.json();
}
async function runBatches(env, stmts) {
  let changes = 0;
  for (let i = 0; i < stmts.length; i += BATCH) {
    const res = await env.DB.batch(stmts.slice(i, i + BATCH));
    for (const x of res) changes += x.meta?.changes || 0;
  }
  return changes;
}
async function ingestNews(env) {
  const items = (await getJson('news-latest.json')).items || [];
  const st = env.DB.prepare(
    `INSERT INTO news (url, source_url, image, description, title, nationality, publisher, pref, topic, detected_at, collected_at)
     VALUES (?1,?2,?3,?4,?5,?6,?7,?8,?9,?10,?11)
     ON CONFLICT(url) DO UPDATE SET
       title = excluded.title, nationality = excluded.nationality,
       source_url = COALESCE(excluded.source_url, news.source_url),
       image = COALESCE(excluded.image, news.image),
       description = COALESCE(excluded.description, news.description),
       pref = COALESCE(excluded.pref, news.pref)
     WHERE news.title IS NOT excluded.title OR news.nationality IS NOT excluded.nationality
        OR (excluded.source_url IS NOT NULL AND news.source_url IS NOT excluded.source_url)
        OR (excluded.image IS NOT NULL AND news.image IS NOT excluded.image)
        OR (excluded.description IS NOT NULL AND news.description IS NOT excluded.description)
        OR (excluded.pref IS NOT NULL AND news.pref IS NOT excluded.pref)`);
  return runBatches(env, items.filter(x => x.url && x.title).map(x => st.bind(
    x.url, nul(x.source_url), nul(x.image), nul(x.description), x.title, nul(x.nationality), nul(x.publisher), nul(x.pref),
    nul(x.topic), nul(x.detected_at), nul(x.collected_at))));
}
async function ingestCourts(env) {
  const items = (await getJson('courts-latest.json')).items || [];
  const st = env.DB.prepare(
    `INSERT INTO courts (id, date, pref, cat, case_no, case_name, court, result, lower_court, kind, url, pdf)
     VALUES (?1,?2,?3,?4,?5,?6,?7,?8,?9,?10,?11,?12)
     ON CONFLICT(id) DO UPDATE SET
       pref = excluded.pref, cat = excluded.cat, case_name = excluded.case_name,
       court = excluded.court, result = excluded.result, lower_court = excluded.lower_court
     WHERE courts.pref IS NOT excluded.pref OR courts.cat IS NOT excluded.cat OR courts.case_name IS NOT excluded.case_name
        OR courts.court IS NOT excluded.court OR courts.result IS NOT excluded.result OR courts.lower_court IS NOT excluded.lower_court`);
  return runBatches(env, items.filter(x => /^\d+$/.test(x.id) && /^\d{4}-\d{2}-\d{2}$/.test(x.date)).map(x => st.bind(
    +x.id, x.date, nul(x.pref), nul(x.cat), nul(x.case_no), nul(x.case_name), nul(x.court), nul(x.result),
    nul(x.lower_court), nul(x.kind), nul(x.url), nul(x.pdf))));
}
async function ingestCases(env) {
  const items = (await getJson('cases.json')).items || [];
  const st = env.DB.prepare(
    `INSERT INTO cases (url, date, pref, cat, title, descr, media, sentence, years, status)
     VALUES (?1,?2,?3,?4,?5,?6,?7,?8,?9,?10)
     ON CONFLICT(url) DO UPDATE SET date = excluded.date, pref = excluded.pref, cat = excluded.cat, title = excluded.title,
       descr = excluded.descr, media = excluded.media, sentence = excluded.sentence, years = excluded.years, status = excluded.status
     WHERE cases.title IS NOT excluded.title OR cases.descr IS NOT excluded.descr OR cases.sentence IS NOT excluded.sentence
        OR cases.date IS NOT excluded.date OR cases.cat IS NOT excluded.cat OR cases.status IS NOT excluded.status`);
  return runBatches(env, items.filter(x => x.url && x.title && /^\d{4}-\d{2}-\d{2}$/.test(x.date)).map(x => st.bind(
    x.url, x.date, nul(x.pref), nul(x.cat), x.title, nul(x.desc), nul(x.media), nul(x.sentence),
    x.years === null || x.years === undefined || x.years === '' ? null : Number(x.years), x.status || 'judgment')));
}
async function ingestWanted(env) {
  const items = ((await getJson('wanted.json')).items || []).filter(x => x.name);
  if (!items.length) throw new Error('wanted.json has no items'); // 取得失敗時に全員を消さない
  const started = isoNow();
  const st = env.DB.prepare(
    `INSERT INTO wanted (name, agency, age, photo, features, charges, url, source, last_seen, active)
     VALUES (?1,?2,?3,?4,?5,?6,?7,?8,?9,1)
     ON CONFLICT(name, agency) DO UPDATE SET age = excluded.age, photo = excluded.photo, features = excluded.features,
       charges = excluded.charges, url = excluded.url, source = excluded.source, last_seen = excluded.last_seen, active = 1`);
  const stmts = items.map(x => st.bind(x.name, x.agency || '', Number.isInteger(x.age) ? x.age : null, nul(x.photo),
    nul(x.features), nul(x.charges), nul(x.url), nul(x.source), started));
  stmts.push(env.DB.prepare('UPDATE wanted SET active = 0 WHERE active = 1 AND last_seen < ?1').bind(started));
  return runBatches(env, stmts);
}
async function ingestAll(env) {
  const res = {};
  const log = env.DB.prepare('INSERT INTO ingest_log (source, ok, rows_affected, error) VALUES (?1,?2,?3,?4)');
  for (const [name, fn] of [['news', ingestNews], ['wanted', ingestWanted], ['cases', ingestCases], ['courts', ingestCourts]]) {
    try {
      const n = await fn(env);
      res[name] = n;
      await log.bind(name, 1, n, null).run();
    } catch (e) {
      const msg = String(e.message || e).slice(0, 500);
      res[name] = 'error: ' + msg.slice(0, 200);
      await log.bind(name, 0, null, msg).run();
    }
  }
  await env.DB.prepare('DELETE FROM ingest_log WHERE ran_at < ?1').bind(isoNow(-90 * 86400e3)).run();
  await env.DB.prepare('DELETE FROM messages WHERE created_at < ?1').bind(isoNow(-180 * 86400e3)).run();
  return res;
}

export default {
  async fetch(request, env, ctx) {
    const url = new URL(request.url);
    const site = (env.ALLOWED_ORIGINS || 'https://kokoaru-ltd.github.io').split(',')[0];
    try {
      if (request.method === 'OPTIONS') {
        const ok = request.headers.get('Origin') === site;
        return new Response(null, { status: ok ? 204 : 403, headers: ok ? {
          'Access-Control-Allow-Origin': site, 'Access-Control-Allow-Methods': 'GET, POST',
          'Access-Control-Allow-Headers': 'Content-Type', 'Access-Control-Max-Age': '86400' } : {} });
      }
      if (request.method === 'POST' && url.pathname === '/api/contact') return await handleContact(request, env, site);
      if (request.method === 'POST' && url.pathname === '/api/ingest') {
        if (!(await authorized(request, env.INGEST_TOKEN))) return json({ error: 'unauthorized' }, 401);
        return json(await ingestAll(env));
      }
      if (request.method === 'POST' && url.pathname === '/api/enrich') {
        if (!(await authorized(request, env.INGEST_TOKEN))) return json({ error: 'unauthorized' }, 401);
        return json(await enrich(env));
      }
      if (request.method === 'GET' && url.pathname === '/api/stats') {
        if (!(await authorized(request, env.INGEST_TOKEN))) return json({ error: 'unauthorized' }, 401);
        return json(await readStats(env));
      }
      if (request.method !== 'GET') return json({ error: 'method not allowed' }, 405, site);
      let key, produce;
      if (url.pathname === '/api/news') {
        const off = Number(url.searchParams.get('offset') || '0');
        if (!Number.isInteger(off) || off < 0 || off > MAX_OFFSET || off % PAGE !== 0) return json({ error: 'bad offset' }, 400, site);
        key = `${url.origin}/api/news?offset=${off}`;
        produce = () => readNews(off, env);
      } else if (url.pathname === '/api/wanted') {
        key = `${url.origin}/api/wanted`;
        produce = () => readWanted(env);
      } else {
        return json({ error: 'not found' }, 404, site);
      }
      // 正規化した URL をキーに 5 分キャッシュ（余計なパラメータでキャッシュを外して D1 を消耗させる攻撃を防ぐ）
      const cache = typeof caches !== 'undefined' ? caches.default : null;
      const hit = cache ? await cache.match(key) : null;
      if (hit) return hit;
      const res = json(await produce(), 200, site, 300);
      if (cache && ctx?.waitUntil) ctx.waitUntil(cache.put(key, res.clone()));
      return res;
    } catch (e) {
      return json({ error: 'internal error' }, 500, site);
    }
  },
  async scheduled(event, env, ctx) {
    // 6時間ごと: 取り込み / 10分ごと: サムネイル・説明文の補完
    ctx.waitUntil(event.cron === '*/10 * * * *' ? enrich(env) : ingestAll(env));
  },
};
