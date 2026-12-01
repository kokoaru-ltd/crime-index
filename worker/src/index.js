// CRIME INDEX 問い合わせ受付 Worker（Cloudflare Workers 無料枠 + D1）
// スパム・詐欺対策:
//  1. Turnstile（サーバー側で検証。action と hostname も照合）
//  2. 送信元 Origin を Pages のドメインだけに限定
//  3. ハニーポット欄・入力時間チェック（bot には成功を装って保存しない）
//  4. IP ごとの送信回数制限（IP はソルト付きハッシュで保存し、生 IP は保存しない）＋全体の日次上限
//  5. 本文の URL は 2 個まで・文字数制限・メール形式検証
//  6. 送信者へ自動返信メールを送らない（フォームをスパム中継に使わせない）
//  7. 通知（任意の Discord Webhook）には本文を含めない
//  8. 保存期間を過ぎたデータを毎日自動削除

const KINDS = new Set(['removal', 'correction', 'other']);
const LIMIT_HOUR = 3, LIMIT_DAY = 10, LIMIT_GLOBAL_DAY = 200, MIN_FILL_MS = 4000;

function json(body, status, origin) {
  const h = {
    'Content-Type': 'application/json; charset=utf-8',
    'Cache-Control': 'no-store',
    'X-Content-Type-Options': 'nosniff',
    'Referrer-Policy': 'no-referrer',
  };
  if (origin) Object.assign(h, { 'Access-Control-Allow-Origin': origin, Vary: 'Origin' });
  return new Response(JSON.stringify(body), { status, headers: h });
}

async function sha256(text) {
  const buf = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(text));
  return [...new Uint8Array(buf)].map(b => b.toString(16).padStart(2, '0')).join('');
}

function newId() {
  const a = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789', r = crypto.getRandomValues(new Uint8Array(10));
  return [...r].map(x => a[x % a.length]).join('');
}

const isHttpUrl = s => { try { return ['http:', 'https:'].includes(new URL(s).protocol); } catch { return false; } };
const clean = (v, max) => String(v ?? '').replace(/[\u0000-\u0008\u000B\u000C\u000E-\u001F\u007F]/g, '').trim().slice(0, max);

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

async function handleContact(request, env, ctx, origin) {
  if (!(request.headers.get('Content-Type') || '').includes('application/json')) return json({ error: '不正なリクエストです。' }, 415, origin);
  const raw = await request.text();
  if (raw.length > 8000) return json({ error: '内容が長すぎます。' }, 413, origin);
  let d;
  try { d = JSON.parse(raw); } catch { return json({ error: '不正なリクエストです。' }, 400, origin); }
  if (!d || typeof d !== 'object') return json({ error: '不正なリクエストです。' }, 400, origin);

  // bot らしきものには成功を装う（判定方法を学習させない）。保存も通知もしない。
  if (clean(d.website, 200) || Number(d.elapsed) < MIN_FILL_MS) return json({ ok: true, id: newId() }, 200, origin);

  const v = validate(d);
  if (v.error) return json({ error: v.error }, 400, origin);

  const ip = request.headers.get('CF-Connecting-IP') || '';
  if (!(await verifyTurnstile(env, clean(d.token, 2048), ip))) return json({ error: '確認に失敗しました。ページを再読み込みしてやり直してください。' }, 403, origin);

  const ipHash = await sha256(ip + '|' + env.IP_SALT);
  const now = Date.now(), hourAgo = new Date(now - 3600e3).toISOString(), dayAgo = new Date(now - 86400e3).toISOString();
  const c = await env.DB.prepare(
    'SELECT SUM(created_at > ?1 AND ip_hash = ?3) AS h, SUM(ip_hash = ?3) AS d, COUNT(*) AS g FROM messages WHERE created_at > ?2'
  ).bind(hourAgo, dayAgo, ipHash).first();
  if ((c?.h || 0) >= LIMIT_HOUR || (c?.d || 0) >= LIMIT_DAY) return json({ error: '送信回数の上限に達しました。時間をおいてお試しください。' }, 429, origin);
  if ((c?.g || 0) >= LIMIT_GLOBAL_DAY) return json({ error: '現在受付を一時停止しています。時間をおいてお試しください。' }, 503, origin);

  const id = newId();
  await env.DB.prepare(
    'INSERT INTO messages (id, created_at, kind, target, message, email, ip_hash, user_agent, status) VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9)'
  ).bind(id, new Date(now).toISOString(), v.kind, v.target, v.message, v.email, ipHash,
    clean(request.headers.get('User-Agent'), 200), 'new').run();

  if (env.DISCORD_WEBHOOK_URL) {
    const label = { removal: '削除依頼', correction: '誤りの指摘', other: 'その他' }[v.kind];
    ctx.waitUntil(fetch(env.DISCORD_WEBHOOK_URL, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ content: `CRIME INDEX: 新しい問い合わせ（${label}）受付番号 ${id}。内容は Cloudflare D1 で確認してください。`, allowed_mentions: { parse: [] } }),
    }).catch(() => {}));
  }
  return json({ ok: true, id }, 200, origin);
}

export default {
  async fetch(request, env, ctx) {
    const url = new URL(request.url);
    const origin = request.headers.get('Origin') || '';
    const allowed = origin === env.ALLOWED_ORIGIN ? origin : '';
    if (url.pathname !== '/contact') return json({ error: 'not found' }, 404);
    if (request.method === 'OPTIONS') {
      if (!allowed) return new Response(null, { status: 403 });
      return new Response(null, {
        status: 204,
        headers: {
          'Access-Control-Allow-Origin': allowed, 'Access-Control-Allow-Methods': 'POST',
          'Access-Control-Allow-Headers': 'Content-Type', 'Access-Control-Max-Age': '86400', Vary: 'Origin',
        },
      });
    }
    if (request.method !== 'POST') return json({ error: 'method not allowed' }, 405, allowed);
    if (!allowed) return json({ error: 'forbidden' }, 403);
    try {
      return await handleContact(request, env, ctx, allowed);
    } catch {
      return json({ error: '一時的なエラーです。時間をおいてお試しください。' }, 500, allowed);
    }
  },
  // 保存期間（既定 180 日）を過ぎた問い合わせを削除
  async scheduled(_event, env) {
    const days = Number(env.RETENTION_DAYS || 180);
    await env.DB.prepare('DELETE FROM messages WHERE created_at < ?1').bind(new Date(Date.now() - days * 86400e3).toISOString()).run();
  },
};
