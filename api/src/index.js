// CRIME INDEX データ API / 取り込み Worker（Cloudflare Workers + D1）
const DATA_BASE = 'https://kokoaru-ltd.github.io/crime-index/data/';
const BATCH = 80;

const json = (body, status = 200, origin = '', maxAge = 0) =>
  new Response(JSON.stringify(body), {
    status,
    headers: {
      'Content-Type': 'application/json; charset=utf-8',
      'X-Content-Type-Options': 'nosniff',
      'Cache-Control': maxAge ? `public, max-age=${maxAge}` : 'no-store',
      ...(origin ? { 'Access-Control-Allow-Origin': origin, Vary: 'Origin' } : {}),
    },
  });

const nul = v => (v === undefined || v === null || v === '' ? null : String(v));
const num = (v, d, lo, hi) => {
  const n = parseInt(v, 10);
  return Number.isFinite(n) ? Math.min(hi, Math.max(lo, n)) : d;
};
const like = q => '%' + q.replace(/[\\%_]/g, m => '\\' + m) + '%';
const isoDaysAgo = d => new Date(Date.now() - d * 86400e3).toISOString().replace('T', ' ').slice(0, 19);

// ---------- 読み出し ----------
async function readNews(url, env) {
  const p = url.searchParams, where = [], args = [];
  if (nul(p.get('pref'))) { where.push('pref = ?'); args.push(p.get('pref').slice(0, 10)); }
  if (nul(p.get('q'))) { where.push("title LIKE ? ESCAPE '\\'"); args.push(like(p.get('q').slice(0, 50))); }
  const w = where.length ? 'WHERE ' + where.join(' AND ') : '';
  const r = await env.DB.prepare(
    `SELECT url, source_url, image, title, nationality, publisher, pref, topic, detected_at, collected_at
       FROM news ${w} ORDER BY detected_at DESC LIMIT ? OFFSET ?`
  ).bind(...args, num(p.get('limit'), 300, 1, 1000), num(p.get('offset'), 0, 0, 100000)).all();
  return r.results;
}

async function readCourts(url, env) {
  const p = url.searchParams, where = [], args = [];
  for (const k of ['cat', 'pref']) if (nul(p.get(k))) { where.push(`${k} = ?`); args.push(p.get(k).slice(0, 20)); }
  if (/^\d{4}$/.test(p.get('year') || '')) { where.push('date >= ? AND date < ?'); args.push(p.get('year') + '-01-01', (+p.get('year') + 1) + '-01-01'); }
  if (nul(p.get('q'))) { where.push("(case_name LIKE ? ESCAPE '\\' OR court LIKE ? ESCAPE '\\')"); const l = like(p.get('q').slice(0, 50)); args.push(l, l); }
  const w = where.length ? 'WHERE ' + where.join(' AND ') : '';
  const total = (await env.DB.prepare(`SELECT COUNT(*) AS n FROM courts ${w}`).bind(...args).first()).n;
  const r = await env.DB.prepare(
    `SELECT id, date, pref, cat, case_no, case_name, court, result, lower_court, kind, url, pdf
       FROM courts ${w} ORDER BY date DESC, id DESC LIMIT ? OFFSET ?`
  ).bind(...args, num(p.get('limit'), 30, 1, 200), num(p.get('offset'), 0, 0, 100000)).all();
  return { total, items: r.results };
}

async function readWanted(env) {
  const r = await env.DB.prepare(
    'SELECT name, age, photo, features, charges, agency, url, source, last_seen FROM wanted WHERE active = 1 ORDER BY name'
  ).all();
  return { items: r.results };
}

async function readStats(env) {
  const out = {};
  for (const t of ['news', 'courts', 'cases', 'wanted']) {
    out[t] = (await env.DB.prepare(`SELECT COUNT(*) AS n FROM ${t}`).first()).n;
  }
  out.recent_ingest = (await env.DB.prepare(
    'SELECT ran_at, source, ok, rows_affected, error FROM ingest_log ORDER BY id DESC LIMIT 8'
  ).all()).results;
  return out;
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
    `INSERT INTO news (url, source_url, image, title, nationality, publisher, pref, topic, detected_at, collected_at)
     VALUES (?1,?2,?3,?4,?5,?6,?7,?8,?9,?10)
     ON CONFLICT(url) DO UPDATE SET
       title = excluded.title, nationality = excluded.nationality,
       source_url = COALESCE(excluded.source_url, news.source_url),
       image = COALESCE(excluded.image, news.image),
       pref = COALESCE(excluded.pref, news.pref)
     WHERE news.title IS NOT excluded.title OR news.nationality IS NOT excluded.nationality
        OR (excluded.source_url IS NOT NULL AND news.source_url IS NOT excluded.source_url)
        OR (excluded.image IS NOT NULL AND news.image IS NOT excluded.image)
        OR (excluded.pref IS NOT NULL AND news.pref IS NOT excluded.pref)`);
  const stmts = items.filter(x => x.url && x.title).map(x => st.bind(
    x.url, nul(x.source_url), nul(x.image), x.title, nul(x.nationality), nul(x.publisher), nul(x.pref), nul(x.topic),
    nul(x.detected_at), nul(x.collected_at)));
  return runBatches(env, stmts);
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
  const stmts = items.filter(x => /^\d+$/.test(x.id) && /^\d{4}-\d{2}-\d{2}$/.test(x.date)).map(x => st.bind(
    +x.id, x.date, nul(x.pref), nul(x.cat), nul(x.case_no), nul(x.case_name), nul(x.court), nul(x.result),
    nul(x.lower_court), nul(x.kind), nul(x.url), nul(x.pdf)));
  return runBatches(env, stmts);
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
  const stmts = items.filter(x => x.url && x.title && /^\d{4}-\d{2}-\d{2}$/.test(x.date)).map(x => st.bind(
    x.url, x.date, nul(x.pref), nul(x.cat), x.title, nul(x.desc), nul(x.media), nul(x.sentence),
    x.years === null || x.years === undefined || x.years === '' ? null : Number(x.years), x.status || 'judgment'));
  return runBatches(env, stmts);
}

async function ingestWanted(env) {
  const items = ((await getJson('wanted.json')).items || []).filter(x => x.name);
  if (!items.length) throw new Error('wanted.json has no items'); // 取得失敗時に全員を消さない
  const started = new Date().toISOString().replace('T', ' ').slice(0, 19);
  const st = env.DB.prepare(
    `INSERT INTO wanted (name, agency, age, photo, features, charges, url, source, last_seen, active)
     VALUES (?1,?2,?3,?4,?5,?6,?7,?8,?9,1)
     ON CONFLICT(name, agency) DO UPDATE SET age = excluded.age, photo = excluded.photo, features = excluded.features,
       charges = excluded.charges, url = excluded.url, source = excluded.source, last_seen = excluded.last_seen, active = 1`);
  const stmts = items.map(x => st.bind(x.name, x.agency || '', Number.isInteger(x.age) ? x.age : null, nul(x.photo),
    nul(x.features), nul(x.charges), nul(x.url), nul(x.source), started));
  // 公式から消えた人は active=0（公開 API には出ない）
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
  await env.DB.prepare('DELETE FROM ingest_log WHERE ran_at < ?1').bind(isoDaysAgo(90)).run();
  return res;
}

async function sameToken(a, b) {
  const h = async s => new Uint8Array(await crypto.subtle.digest('SHA-256', new TextEncoder().encode(s)));
  const [x, y] = [await h(a), await h(b)];
  return crypto.subtle.timingSafeEqual(x, y);
}

export default {
  async fetch(request, env, ctx) {
    const url = new URL(request.url);
    const allowed = (env.ALLOWED_ORIGINS || 'https://kokoaru-ltd.github.io').split(',');
    const origin = allowed.includes(request.headers.get('Origin') || '') ? request.headers.get('Origin') : '';
    if (request.method === 'OPTIONS') {
      return new Response(null, { status: origin ? 204 : 403, headers: origin ? {
        'Access-Control-Allow-Origin': origin, 'Access-Control-Allow-Methods': 'GET', 'Access-Control-Max-Age': '86400', Vary: 'Origin' } : {} });
    }
    try {
      if (request.method === 'POST' && url.pathname === '/api/ingest') {
        const auth = request.headers.get('Authorization') || '';
        if (!env.INGEST_TOKEN || !auth.startsWith('Bearer ') || !(await sameToken(auth.slice(7), env.INGEST_TOKEN))) {
          return json({ error: 'unauthorized' }, 401);
        }
        return json(await ingestAll(env));
      }
      if (request.method !== 'GET') return json({ error: 'method not allowed' }, 405, origin);
      const site = allowed[0];  // CORS は常にサイトのオリジン（キャッシュと両立させるため固定）
      const cache = typeof caches !== 'undefined' ? caches.default : null;
      const hit = cache ? await cache.match(request) : null;
      if (hit) return hit;
      let res;
      if (url.pathname === '/api/news') res = json(await readNews(url, env), 200, site, 300);
      else if (url.pathname === '/api/courts') res = json(await readCourts(url, env), 200, site, 300);
      else if (url.pathname === '/api/wanted') res = json(await readWanted(env), 200, site, 300);
      else if (url.pathname === '/api/stats') res = json(await readStats(env), 200, site, 60);
      else return json({ error: 'not found' }, 404, site);
      if (cache && ctx?.waitUntil) ctx.waitUntil(cache.put(request, res.clone()));
      return res;
    } catch (e) {
      return json({ error: 'internal error' }, 500, origin);
    }
  },
  async scheduled(_event, env, ctx) {
    ctx.waitUntil(ingestAll(env));
  },
};
