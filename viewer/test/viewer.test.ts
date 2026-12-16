import { SELF } from "cloudflare:test";
import { describe, expect, it } from "vitest";
import { requestKey } from "../src/index";

const BASE = "https://world.test";
const AUTH = { authorization: "Bearer test-token" };
const enc = new TextEncoder();

async function sha(s: string) {
  const d = await crypto.subtle.digest("SHA-256", enc.encode(s));
  return [...new Uint8Array(d)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

async function publish(name: string, responses: Record<string, unknown>, part = "world") {
  const blobs: Record<string, string> = {};
  const index: Record<string, string> = {};
  for (const [k, v] of Object.entries(responses)) {
    const body = typeof v === "string" ? v : JSON.stringify(v);
    index[k] = await sha(body);
    blobs[index[k]!] = body;
  }
  const indexBody = JSON.stringify(index);
  const indexHash = await sha(indexBody);
  blobs[indexHash] = indexBody;
  const r = await SELF.fetch(`${BASE}/api/publish/missing`, {
    method: "POST", headers: AUTH, body: JSON.stringify({ hashes: Object.keys(blobs) }),
  });
  const { missing } = (await r.json()) as { missing: string[] };
  for (const h of missing) {
    const put = await SELF.fetch(`${BASE}/api/publish/blob/${h}`, { method: "PUT", headers: AUTH, body: blobs[h] });
    expect(put.status).toBe(200);
  }
  const c = await SELF.fetch(`${BASE}/api/publish/commit`, {
    method: "POST", headers: AUTH,
    body: JSON.stringify({ part, name, title: "Tandem", index: indexHash, world_now: "2026-10-12T07:00:00Z", stats: { events: 3 } }),
  });
  expect(c.status).toBe(200);
  return missing;
}

describe("viewer", () => {
  it("builds request keys like world.publish.key", () => {
    expect(requestKey("/timeline", new URLSearchParams("limit=25&history=false"))).toBe("/timeline?history=false&limit=25");
    expect(requestKey("/github/a/b/tree", new URLSearchParams("path=tandem%2Fweb.py"))).toBe("/github/a/b/tree?path=tandem/web.py");
    expect(requestKey("/overview", new URLSearchParams())).toBe("/overview");
  });

  it("refuses to publish without the token, and never writes through the UI API", async () => {
    expect((await SELF.fetch(`${BASE}/api/publish/missing`, { method: "POST", body: "{}" })).status).toBe(401);
    expect((await SELF.fetch(`${BASE}/api/publish/missing`, {
      method: "POST", headers: { authorization: "Bearer nope" }, body: "{}" })).status).toBe(401);
    expect((await SELF.fetch(`${BASE}/w/tandem/api/act`, { method: "POST", body: "{}" })).status).toBe(405);
  });

  it("rejects a blob whose body doesn't match its hash", async () => {
    const r = await SELF.fetch(`${BASE}/api/publish/blob/${"0".repeat(64)}`, { method: "PUT", headers: AUTH, body: "{}" });
    expect(r.status).toBe(400);
  });

  it("serves a published snapshot read-only and uploads only what changed", async () => {
    const first = await publish("tandem", {
      "/overview": { name: "Tandem", now: "2026-10-12T07:00:00Z", stats: {} },
      "/timeline?history=false&limit=25": { events: [] },
      "/github/tandem/web/tree?path=tandem/web.py": { type: "file", content: "x" },
    });
    expect(first.length).toBe(4);

    const page = await SELF.fetch(`${BASE}/w/tandem/`);
    const text = await page.text();
    expect(text).toContain('window.WORLD_API="/w/tandem/api"');
    expect(text).toContain("window.WORLD_READONLY=true");
    expect((await SELF.fetch(`${BASE}/ui/static/app.js`)).headers.get("content-type")).toContain("javascript");

    const o = (await (await SELF.fetch(`${BASE}/w/tandem/api/overview`)).json()) as { name: string; published_at: string };
    expect(o.name).toBe("Tandem");
    expect(o.published_at).toMatch(/^20/);
    const t = await SELF.fetch(`${BASE}/w/tandem/api/timeline?limit=25&history=false`);
    expect(await t.json()).toEqual({ events: [] });
    const f = await SELF.fetch(`${BASE}/w/tandem/api/github/tandem/web/tree?path=${encodeURIComponent("tandem/web.py")}`);
    expect(((await f.json()) as { content: string }).content).toBe("x");
    expect((await SELF.fetch(`${BASE}/w/tandem/api/timeline?limit=7`)).status).toBe(404);

    // A second publish where only the timeline changed uploads just that response and the new index.
    const second = await publish("tandem", {
      "/overview": { name: "Tandem", now: "2026-10-12T07:00:00Z", stats: {} },
      "/timeline?history=false&limit=25": { events: [{ id: 1 }] },
      "/github/tandem/web/tree?path=tandem/web.py": { type: "file", content: "x" },
    });
    expect(second.length).toBe(2);
    expect(await (await SELF.fetch(`${BASE}/w/tandem/api/timeline?history=false&limit=25`)).json()).toEqual({ events: [{ id: 1 }] });

    const home = await SELF.fetch(`${BASE}/`, { redirect: "manual" });
    expect(home.status).toBe(302);
    expect(home.headers.get("location")).toBe(`${BASE}/w/tandem/`);
    const gh = await SELF.fetch(`${BASE}/github/tandem/web/pull/8`, { redirect: "manual" });
    expect(gh.headers.get("location")).toBe(`${BASE}/w/tandem/#/github/tandem/web/pull/8`);
  });

  it("serves the agent's published console next to the world", async () => {
    expect((await SELF.fetch(`${BASE}/w/tandem/agent/`)).status).toBe(404);
    await publish("tandem", {
      page: "<html><head><title>glicko</title></head><body>console</body></html>",
      "/state": { agent: "glicko-bot" },
      "/memory?path=notes/team.md": { content: "# Team" },
    }, "agent");
    const page = await (await SELF.fetch(`${BASE}/w/tandem/agent/`)).text();
    expect(page).toContain('window.GLICKO_API="/w/tandem/agent/api"');
    expect(page).toContain("window.GLICKO_READONLY=true");
    expect(await (await SELF.fetch(`${BASE}/w/tandem/agent/api/state`)).json()).toEqual({ agent: "glicko-bot" });
    const mem = await SELF.fetch(`${BASE}/w/tandem/agent/api/memory?path=${encodeURIComponent("notes/team.md")}`);
    expect(await mem.json()).toEqual({ content: "# Team" });
    const o = (await (await SELF.fetch(`${BASE}/w/tandem/api/overview`)).json()) as { agent_ui: string };
    expect(o.agent_ui).toBe("/w/tandem/agent/");
  });
});
