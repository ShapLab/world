// world viewer: serves read-only snapshots of worlds published with `world publish`.
//
// A snapshot is every response the inspector UI can ask for, computed by the world
// itself. Responses live in R2 under blobs/<sha256>; an index blob maps request keys
// (API path + sorted, decoded query) to hashes; D1 points each world at its latest
// index. The UI is the world's own inspector (src/world/ui/static), with its controls
// hidden. The agent working in the world can publish its own console the same way
// (part "agent"): it is served at /w/<name>/agent/ and embedded in the Agent tab.

import INDEX_HTML from "../../src/world/ui/static/index.html";
import APP_JS from "../../src/world/ui/static/app.js";
import STYLE_CSS from "../../src/world/ui/static/style.css";

export interface Env {
  DB: D1Database;
  BLOBS: R2Bucket;
  PUBLISH_TOKEN: string;
}

const NAME = /^[a-z0-9][a-z0-9-]{0,62}$/;
const HASH = /^[0-9a-f]{64}$/;
const MAX_BLOB = 25 * 1024 * 1024;

const json = (data: unknown, status = 200) =>
  new Response(JSON.stringify(data), {
    status,
    headers: { "content-type": "application/json; charset=utf-8", "cache-control": "no-store" },
  });
const notFound = (detail = "Not found") => json({ detail }, 404);
const html = (body: string, status = 200) =>
  new Response(body, { status, headers: { "content-type": "text/html; charset=utf-8", "cache-control": "no-cache" } });
const esc = (s: string) => s.replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);

/** The key a request is stored under: same rule as world.publish.key. */
export function requestKey(path: string, params: URLSearchParams): string {
  const items = [...params.entries()].sort(([a, x], [b, y]) => (a < b ? -1 : a > b ? 1 : x < y ? -1 : x > y ? 1 : 0));
  return path + (items.length ? "?" + items.map(([k, v]) => `${k}=${v}`).join("&") : "");
}

async function sha256(data: ArrayBuffer): Promise<string> {
  const d = await crypto.subtle.digest("SHA-256", data);
  return [...new Uint8Array(d)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

async function authorized(req: Request, env: Env): Promise<boolean> {
  const got = (req.headers.get("authorization") || "").replace(/^Bearer /, "");
  if (!env.PUBLISH_TOKEN || !got) return false;
  const enc = new TextEncoder();
  const [a, b] = await Promise.all([enc.encode(got), enc.encode(env.PUBLISH_TOKEN)].map((x) => crypto.subtle.digest("SHA-256", x)));
  return crypto.subtle.timingSafeEqual(a!, b!);
}

interface WorldRow {
  name: string;
  title: string;
  index_hash: string;
  world_now: string | null;
  stats: string | null;
  published_at: string;
}

// Indexes are immutable (named by their hash), so an isolate can keep a few.
const indexes = new Map<string, Record<string, string>>();
async function loadIndex(env: Env, hash: string): Promise<Record<string, string> | null> {
  const hit = indexes.get(hash);
  if (hit) return hit;
  const obj = await env.BLOBS.get(`blobs/${hash}`);
  if (!obj) return null;
  const idx = (await obj.json()) as Record<string, string>;
  if (indexes.size > 20) indexes.delete(indexes.keys().next().value!);
  indexes.set(hash, idx);
  return idx;
}

const world = (env: Env, name: string) =>
  env.DB.prepare("SELECT * FROM worlds WHERE name = ?").bind(name).first<WorldRow>();

interface AgentRow {
  name: string;
  agent: string;
  index_hash: string;
  published_at: string;
}
const agent = (env: Env, name: string) =>
  env.DB.prepare("SELECT * FROM agents WHERE name = ?").bind(name).first<AgentRow>();

async function lookup(env: Env, indexHash: string, k: string): Promise<R2ObjectBody | null> {
  const hash = (await loadIndex(env, indexHash))?.[k];
  return hash ? env.BLOBS.get(`blobs/${hash}`) : null;
}

async function serveApi(env: Env, name: string, path: string, params: URLSearchParams): Promise<Response> {
  const w = await world(env, name);
  if (!w) return notFound(`No world named ${name}`);
  const obj = await lookup(env, w.index_hash, requestKey(path, params));
  if (!obj) return notFound("Not in this snapshot");
  if (path === "/overview") {
    const a = await agent(env, name);
    return json({ ...((await obj.json()) as object), published_at: w.published_at, agent_ui: a ? `/w/${name}/agent/` : null });
  }
  return new Response(obj.body, { headers: { "content-type": "application/json; charset=utf-8", "cache-control": "no-store" } });
}

async function serveAgent(env: Env, name: string, rest: string, params: URLSearchParams): Promise<Response> {
  const a = await agent(env, name);
  if (!a) return notFound(`No agent console published for ${name}`);
  if (rest === "/") {
    const page = await lookup(env, a.index_hash, "page");
    if (!page) return notFound("No page");
    const boot = `<script>window.GLICKO_API=${JSON.stringify(`/w/${name}/agent/api`)};window.GLICKO_READONLY=true;</script>`;
    return html((await page.text()).replace("</head>", `${boot}\n</head>`));
  }
  if (!rest.startsWith("/api/")) return notFound();
  const obj = await lookup(env, a.index_hash, requestKey(rest.slice(4), params));
  if (!obj) return notFound("Not in this snapshot");
  return new Response(obj.body, { headers: { "content-type": "application/json; charset=utf-8", "cache-control": "no-store" } });
}

function inspector(name: string): Response {
  const boot = `<script>window.WORLD_API=${JSON.stringify(`/w/${name}/api`)};window.WORLD_READONLY=true;</script>`;
  return html(INDEX_HTML.replace('<script src="/ui/static/app.js">', `${boot}\n<script src="/ui/static/app.js">`));
}

async function home(env: Env): Promise<Response> {
  const { results } = await env.DB.prepare("SELECT * FROM worlds ORDER BY published_at DESC").all<WorldRow>();
  const rows = results.map((w) => {
    const s = w.stats ? (JSON.parse(w.stats) as Record<string, number>) : {};
    return `<tr><td><a href="/w/${esc(w.name)}/">${esc(w.title)}</a> <span class="muted mono small">${esc(w.name)}</span></td>
      <td class="small">${s.events ?? "?"} events · ${s.agent_calls ?? "?"} agent tool calls</td>
      <td class="small muted">world time ${esc(w.world_now || "")}<br>published ${esc(w.published_at)}</td></tr>`;
  });
  return html(`<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>worlds</title><link rel="stylesheet" href="/ui/static/style.css"></head><body>
<header id="top"><a class="brand" href="/"><span class="dot"></span><span>worlds</span></a></header>
<main id="main"><div class="card"><h1>Published worlds</h1>
<p class="muted small">Read-only snapshots of simulated companies. Publish one with <code>world publish &lt;world-dir&gt; --name &lt;name&gt;</code>.</p>
${rows.length ? `<table>${rows.join("")}</table>` : '<div class="empty">Nothing has been published yet.</div>'}</div></main></body></html>`);
}

async function publishApi(req: Request, env: Env, action: string, arg: string | undefined): Promise<Response> {
  if (!(await authorized(req, env))) return json({ detail: "Unauthorized" }, 401);
  if (action === "missing" && req.method === "POST") {
    const { hashes } = (await req.json()) as { hashes: string[] };
    if (!Array.isArray(hashes) || hashes.length > 1000 || !hashes.every((h) => HASH.test(h)))
      return json({ detail: "hashes: up to 1000 sha256 hex strings" }, 400);
    const have = new Set<string>();
    for (let i = 0; i < hashes.length; i += 90) {
      const part = hashes.slice(i, i + 90);
      const { results } = await env.DB.prepare(`SELECT hash FROM blobs WHERE hash IN (${part.map(() => "?").join(",")})`)
        .bind(...part).all<{ hash: string }>();
      results.forEach((r) => have.add(r.hash));
    }
    return json({ missing: hashes.filter((h) => !have.has(h)) });
  }
  if (action === "blob" && req.method === "PUT" && arg && HASH.test(arg)) {
    const body = await req.arrayBuffer();
    if (body.byteLength > MAX_BLOB) return json({ detail: "Blob too large" }, 413);
    if ((await sha256(body)) !== arg) return json({ detail: "Body does not match its hash" }, 400);
    await env.BLOBS.put(`blobs/${arg}`, body, { httpMetadata: { contentType: "application/json" } });
    await env.DB.prepare("INSERT OR IGNORE INTO blobs (hash, size, created_at) VALUES (?, ?, ?)")
      .bind(arg, body.byteLength, new Date().toISOString()).run();
    return json({ ok: true });
  }
  if (action === "commit" && req.method === "POST") {
    const b = (await req.json()) as { part?: string; name: string; title: string; index: string; world_now?: string; stats?: unknown };
    if (!NAME.test(b.name || "")) return json({ detail: "name: lowercase letters, digits and dashes" }, 400);
    if (!HASH.test(b.index || "") || !(await env.BLOBS.head(`blobs/${b.index}`))) return json({ detail: "Upload the index first" }, 400);
    const now = new Date().toISOString();
    if (b.part === "agent") {
      await env.DB.prepare(
        `INSERT INTO agents (name, agent, index_hash, world_now, published_at) VALUES (?, ?, ?, ?, ?)
         ON CONFLICT (name) DO UPDATE SET agent = excluded.agent, index_hash = excluded.index_hash,
           world_now = excluded.world_now, published_at = excluded.published_at`,
      ).bind(b.name, String(b.title || "agent").slice(0, 100), b.index, b.world_now ?? null, now).run();
      return json({ ok: true, name: b.name, published_at: now, url: new URL(`/w/${b.name}/#/agent`, req.url).toString() });
    }
    if (b.part && b.part !== "world") return json({ detail: "part: world or agent" }, 400);
    await env.DB.batch([
      env.DB.prepare(
        `INSERT INTO worlds (name, title, index_hash, world_now, stats, published_at) VALUES (?, ?, ?, ?, ?, ?)
         ON CONFLICT (name) DO UPDATE SET title = excluded.title, index_hash = excluded.index_hash,
           world_now = excluded.world_now, stats = excluded.stats, published_at = excluded.published_at`,
      ).bind(b.name, String(b.title || b.name).slice(0, 200), b.index, b.world_now ?? null, JSON.stringify(b.stats ?? {}), now),
      env.DB.prepare("INSERT INTO snapshots (name, index_hash, world_now, published_at) VALUES (?, ?, ?, ?)")
        .bind(b.name, b.index, b.world_now ?? null, now),
    ]);
    return json({ ok: true, name: b.name, published_at: now, url: new URL(`/w/${b.name}/`, req.url).toString() });
  }
  return notFound();
}

export default {
  async fetch(req: Request, env: Env): Promise<Response> {
    const url = new URL(req.url);
    const p = url.pathname;
    let m: RegExpMatchArray | null;

    if ((m = p.match(/^\/api\/publish\/(missing|blob|commit)(?:\/([^/]+))?$/))) return publishApi(req, env, m[1]!, m[2]);
    if (req.method !== "GET" && req.method !== "HEAD") return json({ detail: "This viewer is read-only" }, 405);

    if (p === "/ui/static/app.js") return new Response(APP_JS, { headers: { "content-type": "text/javascript; charset=utf-8", "cache-control": "no-cache" } });
    if (p === "/ui/static/style.css") return new Response(STYLE_CSS, { headers: { "content-type": "text/css; charset=utf-8", "cache-control": "no-cache" } });

    if ((m = p.match(/^\/w\/([^/]+)(\/.*)?$/))) {
      const name = m[1]!;
      if (!NAME.test(name)) return notFound();
      const rest = m[2] ?? "";
      if (rest === "") return Response.redirect(new URL(`/w/${name}/`, url).toString(), 301);
      if (rest === "/") return (await world(env, name)) ? inspector(name) : html("<h1>No such world</h1>", 404);
      if (rest.startsWith("/api/")) return serveApi(env, name, rest.slice(4), url.searchParams);
      if (rest === "/agent") return Response.redirect(new URL(`/w/${name}/agent/`, url).toString(), 301);
      if (rest.startsWith("/agent/")) return serveAgent(env, name, rest.slice(6), url.searchParams);
      return notFound();
    }

    if (p === "/api/worlds") {
      const { results } = await env.DB.prepare(
        "SELECT name, title, world_now, published_at FROM worlds ORDER BY published_at DESC").all();
      return json({ worlds: results });
    }

    // html_url links in world data look like <world>/github/...: open them in the latest world.
    if (p.startsWith("/github/")) {
      const w = await env.DB.prepare("SELECT name FROM worlds ORDER BY published_at DESC LIMIT 1").first<{ name: string }>();
      if (!w) return notFound();
      return Response.redirect(new URL(`/w/${w.name}/#${p}`, url).toString(), 302);
    }

    if (p === "/") {
      const { results } = await env.DB.prepare("SELECT name FROM worlds ORDER BY published_at DESC LIMIT 2").all<{ name: string }>();
      if (results.length === 1) return Response.redirect(new URL(`/w/${results[0]!.name}/`, url).toString(), 302);
      return home(env);
    }
    return notFound();
  },
} satisfies ExportedHandler<Env>;
