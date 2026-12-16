// The world inspector: a read-mostly view of one world, plus "act as" controls.
// No build step. Routes: #/, #/slack/<channel>/<ts>, #/github/<owner>/<repo>/<tab>/..., #/timeline, #/trace, #/agent

const $ = (sel, el = document) => el.querySelector(sel);
const $$ = (sel, el = document) => [...el.querySelectorAll(sel)];
const main = $("#main");
// The hosted viewer (viewer/ in this repo) serves published snapshots: same API, read-only.
const API = window.WORLD_API || "/ui/api";
const READONLY = !!window.WORLD_READONLY;
if (READONLY) document.body.classList.add("readonly");
let O = null;            // overview: people, agent, repos, stats
let lastStats = "";
let busy = false;

// ---------- helpers ----------------------------------------------------------

async function api(path, opts = {}) {
  const r = await fetch(API + path, {
    headers: { "content-type": "application/json" }, ...opts,
    body: opts.body ? JSON.stringify(opts.body) : undefined,
  });
  if (!r.ok) throw new Error(`${r.status} ${await r.text()}`);
  return r.json();
}

async function act(tool, args, actor = currentActor()) {
  const r = await api("/act", { method: "POST", body: { actor, tool, arguments: args } });
  if (!r.successful) { toast(`${tool}: ${r.error}`, true); throw new Error(r.error); }
  toast(`${actor}: ${tool.replace(/^(GITHUB|SLACK)_/, "").toLowerCase().replaceAll("_", " ")}`);
  await refresh(true);
  return r.data;
}

const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

function md(text) {
  // Small, safe Markdown/mrkdwn: code fences, inline code, bold, italics, links, lists, headings, @mentions.
  const parts = String(text ?? "").split(/```/);
  return parts.map((p, i) => {
    if (i % 2) return `<pre>${esc(p.replace(/^\w*\n/, ""))}</pre>`;
    let h = esc(p)
      .replace(/`([^`\n]+)`/g, "<code>$1</code>")
      .replace(/\*\*([^*\n]+)\*\*/g, "<b>$1</b>")
      .replace(/(^|\s)\*([^*\n]+)\*(?=\s|$|[.,!?])/g, "$1<b>$2</b>")
      .replace(/(^|\s)_([^_\n]+)_(?=\s|$|[.,!?])/g, "$1<i>$2</i>")
      .replace(/\[([^\]]+)\]\((https?:[^)\s]+)\)/g, '<a href="$2" target="_blank">$1</a>')
      .replace(/(^|[\s(])(https?:\/\/[^\s<)]+)/g, '$1<a href="$2" target="_blank">$2</a>')
      .replace(/(^|[^\w&])@([a-z0-9][a-z0-9._-]*[a-z0-9])/g, (m, pre, login) =>
        `${pre}<span class="mention ${login === O?.agent ? "agent" : ""}">@${login}</span>`)
      .replace(/^#{1,6} (.*)$/gm, "<b>$1</b>")
      .replace(/^[-*] (.*)$/gm, "• $1");
    return h;
  }).join("");
}

const EMOJI = { rocket: "🚀", tada: "🎉", eyes: "👀", wave: "👋", worried: "😟", raised_hands: "🙌", white_check_mark: "✅",
  thumbsup: "👍", "+1": "👍", heart: "❤️", fire: "🔥", pray: "🙏", chart_with_upwards_trend: "📈", warning: "⚠️", x: "❌",
  bug: "🐛", sweat_smile: "😅", joy: "😂", thinking_face: "🤔", ship: "🚢", rotating_light: "🚨", white_check: "✅" };
const emoji = (name) => EMOJI[name] || `:${name}:`;
const emojify = (html) => html.replace(/:([a-z0-9_+-]+):/g, (m, n) => (EMOJI[n] ? EMOJI[n] : m));

const pad = (n) => String(n).padStart(2, "0");
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
function when(iso) {
  if (!iso) return "";
  const d = typeof iso === "number" ? new Date(iso * 1000) : new Date(iso);
  return `${MONTHS[d.getUTCMonth()]} ${d.getUTCDate()} ${pad(d.getUTCHours())}:${pad(d.getUTCMinutes())}`;
}
function ago(iso) {
  if (!iso || !O) return "";
  const s = (new Date(O.now) - (typeof iso === "number" ? iso * 1000 : new Date(iso))) / 1000;
  if (s < 90) return "just now";
  if (s < 5400) return `${Math.round(s / 60)}m ago`;
  if (s < 129600) return `${Math.round(s / 3600)}h ago`;
  return `${Math.round(s / 86400)}d ago`;
}
function sinceReal(iso) {
  const s = (Date.now() - new Date(iso)) / 1000;
  return s < 60 ? "just now" : s < 3600 ? `${Math.round(s / 60)}m ago` : s < 86400 ? `${Math.round(s / 3600)}h ago` : `${Math.round(s / 86400)}d ago`;
}
const isAgent = (login) => login && O && login === O.agent;
const who = (login) => `<span class="who ${isAgent(login) ? "agent" : ""}">${esc(login || "?")}</span>`;
const pill = (text, cls = "") => `<span class="pill ${cls}">${esc(text)}</span>`;
const initials = (name) => esc((name || "?").split(/[\s-]/).map((w) => w[0]).join("").slice(0, 2).toUpperCase());

function toast(msg, bad = false) {
  const t = $("#toast");
  t.textContent = msg; t.className = bad ? "bad" : ""; t.hidden = false;
  clearTimeout(toast.t); toast.t = setTimeout(() => (t.hidden = true), bad ? 6000 : 2500);
}

function currentActor() { return $("#actor").value; }

// ---------- chrome -----------------------------------------------------------

async function loadOverview() {
  O = await api("/overview");
  $("#company").textContent = O.name;
  document.title = `${O.name} · world`;
  $("#clock").textContent = when(O.now) + " UTC";
  if (READONLY) {
    const ro = $("#ro");
    ro.hidden = false;
    ro.textContent = O.published_at ? `read-only · published ${sinceReal(O.published_at)}` : "read-only";
    ro.title = O.published_at ? `Snapshot published ${new Date(O.published_at).toLocaleString()}` : "";
  }
  const sel = $("#actor");
  if (!sel.options.length) {
    const humans = O.people.filter((p) => !p.is_bot);
    sel.innerHTML = O.people.map((p) => `<option value="${esc(p.login)}">${esc(p.name)}${p.is_agent ? " (agent)" : ""}</option>`).join("");
    sel.value = localStorage.getItem("world.actor") || humans[0]?.login || O.agent;
    sel.onchange = () => { localStorage.setItem("world.actor", sel.value); render(); };
  }
}

$$("[data-adv]").forEach((b) => b.onclick = async () => {
  const r = await api("/clock/advance", { method: "POST", body: { seconds: +b.dataset.adv } });
  toast(`World time is now ${when(r.now)}`);
  refresh(true);
});

// Keep what's being typed and where we're scrolled across re-renders.
function snapshot() {
  const keep = {};
  $$("[data-keep]").forEach((el) => (keep[el.dataset.keep] = el.value));
  const f = document.activeElement?.dataset?.keep;
  return { keep, focus: f, scroll: window.scrollY };
}
function restore(s) {
  $$("[data-keep]").forEach((el) => { if (s.keep[el.dataset.keep] !== undefined) el.value = s.keep[el.dataset.keep]; });
  if (s.focus) $(`[data-keep="${s.focus}"]`)?.focus();
  window.scrollTo(0, s.scroll);
}

async function render(soft = false) {
  if (busy) return;
  busy = true;
  const parts = location.hash.replace(/^#\/?/, "").split("/").filter(Boolean).map(decodeURIComponent);
  const route = parts[0] || "";
  $$("#nav a").forEach((a) => a.classList.toggle("on", a.dataset.route === route));
  const snap = soft ? snapshot() : null;
  try {
    const view = VIEWS[route] || VIEWS[""];
    await view(parts.slice(1));
    if (snap) restore(snap);
  } catch (e) {
    main.innerHTML = `<div class="card err">${esc(e.message)}</div>`;
  } finally { busy = false; }
}

async function refresh(force = false) {
  try { await loadOverview(); } catch { $(".brand .dot").style.background = "var(--bad)"; return; }
  $(".brand .dot").style.background = "var(--ok)";
  const sig = JSON.stringify([O.stats, O.now, O.webhooks]);
  if (force || sig !== lastStats) { lastStats = sig; await render(true); }
}

window.addEventListener("hashchange", () => render());

// ---------- views ------------------------------------------------------------

const VIEWS = {};

VIEWS[""] = async () => {
  const live = (await api("/timeline?limit=25&history=false")).events;
  const recent = live.length ? live : (await api("/timeline?limit=25")).events;
  const s = O.stats;
  main.innerHTML = `
    <div class="card" style="margin-bottom:14px">
      <h1>${esc(O.name)}</h1>
      <div class="muted small mono">${esc(O.root)}</div>
      <div class="stats" style="margin-top:12px">
        <div class="stat"><b>${s.events}</b><span>events</span></div>
        <div class="stat"><b>${s.pending}</b><span>awaiting delivery</span></div>
        <div class="stat"><b>${s.calls}</b><span>tool calls</span></div>
        <div class="stat"><b>${s.agent_calls}</b><span>by the agent</span></div>
        <div class="stat"><b class="${s.agent_errors ? "err" : ""}">${s.agent_errors}</b><span>agent errors</span></div>
      </div>
    </div>
    <div class="grid">
      <div class="card"><h2>People</h2><table>${O.people.map((p) => `
        <tr><td>${who(p.login)}<div class="small muted">${esc(p.name)}</div></td>
        <td class="small">${p.is_agent ? pill("agent", "agent") : esc(p.title || "")}</td></tr>`).join("")}</table></div>
      <div class="card"><h2>Apps</h2><table>
        ${O.repos.map((r) => `<tr class="click" onclick="location.hash='#/github/${r.full_name}'"><td><b>GitHub</b> ${esc(r.full_name)}<div class="small muted">${esc(r.description || "")}</div></td>
          <td class="small">${r.open_issues} open issues<br>${r.open_pulls} open PRs</td></tr>`).join("")}
        <tr class="click" onclick="location.hash='#/slack'"><td><b>Slack</b> ${O.channels} channels</td><td></td></tr>
      </table>
      <h2>Agent</h2>
      <div>${who(O.agent)} ${O.webhooks.length ? pill("subscribed", "ok") : pill("no webhook", "warn")}</div>
      <div class="small muted" style="margin-top:4px">${O.webhooks.map((w) => esc(w.url)).join("<br>") || "Nothing is listening for events. Start an agent and subscribe it (e.g. <code>glicko subscribe</code>)."}</div>
      </div>
    </div>
    <div class="card" style="margin-top:14px"><h2>${live.length ? "Activity since the run began" : "Recent history"}</h2>${timelineTable(recent)}</div>`;
};

// ---------- slack --------------------------------------------------------------

let threadTarget = null; // ts we're replying to

VIEWS.slack = async ([cid, hl]) => {
  const { channels } = await api("/slack/channels");
  if (!channels.length) { main.innerHTML = `<div class="card empty">This world has no Slack workspace.</div>`; return; }
  cid = cid || (channels.find((c) => c.name === "general") || channels[0]).id;
  const ch = await api(`/slack/channels/${cid}`);
  const me = currentActor();
  const side = (list, title) => list.length ? `<div class="group">${title}</div>` + list.map((c) => `
    <a href="#/slack/${c.id}" class="${c.id === ch.id ? "on" : ""} ${c.agent_member ? "" : "noagent"}"
       title="${c.agent_member ? "" : "The agent is not in this conversation and never hears about it"}">
      <span>${c.kind === "im" ? "" : c.kind === "private" ? "🔒 " : "# "}${esc(c.name)}</span><span class="n">${c.messages}</span></a>`).join("") : "";
  const msg = (m, inThread = false) => `
    <div class="msg ${m.ts === hl ? "hl" : ""}" id="m${m.ts.replace(".", "_")}">
      <div class="avatar ${m.author.is_bot ? "agent" : ""}">${initials(m.author.name)}</div>
      <div>
        <div class="meta">${who(m.author.login)} <span class="small muted" title="ts ${m.ts}">${when(+m.ts)}</span>
          ${m.edited ? '<span class="small muted">(edited)</span>' : ""}
          <span class="actions rw">
            ${inThread ? "" : `<button data-reply="${m.ts}" title="Reply in thread as ${esc(me)}">reply</button>`}
            <button data-react="${m.ts}" title="React :eyes: as ${esc(me)}">👀</button>
            <button data-react="${m.ts}" data-emoji="white_check_mark" title="React :white_check_mark: as ${esc(me)}">✅</button>
          </span></div>
        <div class="text md">${emojify(md(m.html))}</div>
        ${m.reactions ? `<div class="reactions">${m.reactions.map((r) => `<span title=":${esc(r.name)}: ${esc(r.logins.join(", "))}">${esc(emoji(r.name))} ${r.count}</span>`).join("")}</div>` : ""}
        ${m.replies?.length ? `<div class="thread">${m.replies.map((x) => msg(x, true)).join("")}</div>` : ""}
      </div>
    </div>`;
  const target = threadTarget && ch.messages.find((m) => m.ts === threadTarget);
  if (!target) threadTarget = null;
  const isMember = ch.members.includes(me);
  main.innerHTML = `
    <div class="split">
      <div class="side">
        ${side(channels.filter((c) => c.kind !== "im"), "Channels")}
        ${side(channels.filter((c) => c.kind === "im"), "Direct messages")}
        <div class="group rw">Start</div>
        <a href="javascript:void 0" id="dm-agent" class="rw"><span>DM ${esc(O.agent)} as ${esc(me)}</span></a>
      </div>
      <div>
        <div class="chan-head"><h1>${ch.kind === "im" ? "" : "#"}${esc(ch.name)}</h1>
          <span class="muted">${esc(ch.topic || "")}</span></div>
        <div class="small muted" style="margin-bottom:8px">${ch.members.length} members: ${ch.members.map(who).join(", ")}
          ${ch.members.includes(O.agent) ? "" : ` · ${pill("agent not in channel", "warn")}`}</div>
        <div class="feed">${ch.messages.map((m) => msg(m)).join("") || '<div class="empty">No messages yet</div>'}</div>
        <div class="composer rw">
          ${target ? `<div class="small">Replying in thread to ${who(target.author.login)}: <span class="muted">${esc(target.text.slice(0, 80))}</span> <a href="javascript:void 0" id="unthread">cancel</a></div>` : ""}
          <textarea data-keep="slack-${ch.id}" id="compose" placeholder="${isMember ? `Message as ${me}. Use @login to mention, e.g. @${O.agent}` : `${me} is not a member of this channel`}" ${isMember ? "" : "disabled"}></textarea>
          <div class="row"><button class="primary" id="post" ${isMember ? "" : "disabled"}>Post as ${esc(me)}</button>
          <span class="small muted">⌘↵ to send · posts through SLACK_SEND_MESSAGE, so the agent gets the same event it would from real Slack</span></div>
        </div>
      </div>
    </div>`;
  $("#post")?.addEventListener("click", async () => {
    const text = $("#compose").value.trim();
    if (!text) return;
    await act("SLACK_SEND_MESSAGE", { channel: ch.id, markdown_text: text, ...(threadTarget ? { thread_ts: threadTarget } : {}) });
    $("#compose").value = ""; threadTarget = null; render(true);
  });
  $("#compose")?.addEventListener("keydown", (e) => { if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) $("#post").click(); });
  $("#unthread")?.addEventListener("click", () => { threadTarget = null; render(true); });
  $$("[data-reply]").forEach((b) => b.onclick = () => { threadTarget = b.dataset.reply; render(true).then(() => $("#compose")?.focus()); });
  $$("[data-react]").forEach((b) => b.onclick = () =>
    act("SLACK_ADD_REACTION_TO_AN_ITEM", { channel: ch.id, timestamp: b.dataset.react, name: b.dataset.emoji || "eyes" }));
  $("#dm-agent").onclick = async () => {
    if (me === O.agent) return toast("Pick a person in 'Act as' first", true);
    const c = await api(`/slack/dm?actor=${encodeURIComponent(me)}&other=${encodeURIComponent(O.agent)}`);
    location.hash = `#/slack/${c.id}`;
  };
  if (hl) document.getElementById("m" + hl.replace(".", "_"))?.scrollIntoView({ block: "center" });
};

// ---------- github -------------------------------------------------------------

VIEWS.github = async (parts) => {
  if (parts.length < 2) {
    if (!O.repos.length) { main.innerHTML = `<div class="card empty">No repositories.</div>`; return; }
    location.replace(`#/github/${O.repos[0].full_name}`);
    return;
  }
  let [owner, repo, tab = "items", ...rest] = parts;
  // Accept GitHub-style paths from html_url links: pull/N, issues/N, commit/SHA, tree/REF/...
  if (tab === "pull" || tab === "issues" && rest.length) { tab = "items"; }
  else if (tab === "issues" || tab === "pulls") { tab = "items"; }
  const base = `#/github/${owner}/${repo}`;
  const tabs = [["items", "Issues & PRs"], ["commits", "Commits"], ["code", "Code"]];
  const head = `<h1>${esc(owner)}/${esc(repo)}</h1>
    <div class="tabs">${tabs.map(([k, l]) => `<a href="${base}/${k}" class="${k === tab ? "on" : ""}">${l}</a>`).join("")}</div>`;
  const R = `/github/${owner}/${repo}`;

  if (tab === "items" && rest.length) return issueView(owner, repo, +rest[0], head, R);
  if (tab === "items") {
    const state = new URLSearchParams(location.hash.split("?")[1] || "").get("state") || "all";
    const { items } = await api(`${R}/items?state=${state}`);
    main.innerHTML = head + `
      <div class="filters">
        ${["open", "closed", "all"].map((s) => `<a href="${base}/items?state=${s}" class="pill ${s === state ? "ok" : ""}">${s}</a>`).join("")}
        <span class="spacer"></span><button id="newissue" class="rw">New issue as ${esc(currentActor())}</button></div>
      <div id="newform" hidden class="actbox rw"><input id="ni-title" data-keep="ni-title" placeholder="Title" style="width:100%">
        <textarea id="ni-body" data-keep="ni-body" placeholder="Describe it the way this person would" style="margin-top:6px"></textarea>
        <div class="row"><button class="primary" id="ni-go">Open issue</button></div></div>
      <div class="card" style="padding:0"><table>
      <tr><th>#</th><th>Title</th><th>State</th><th>Author</th><th>Checks</th><th>Updated</th></tr>
      ${items.map((i) => `<tr class="click" onclick="location.hash='${base}/items/${i.number}'">
        <td class="muted">${i.number}</td>
        <td>${i.is_pull ? "⇄ " : "◯ "}${esc(i.title)} ${i.labels.map((l) => pill(l)).join(" ")}
          ${i.is_pull ? `<div class="small muted mono">${esc(i.head || "")}</div>` : ""}</td>
        <td>${stateBadge(i)}</td><td>${who(i.author)}</td>
        <td>${(i.checks || []).map((c) => pill(c, c === "success" ? "ok" : c === "failure" ? "bad" : "warn")).join(" ")}</td>
        <td class="small muted">${ago(i.updated_at)}</td></tr>`).join("")}
      </table>${items.length ? "" : '<div class="empty">Nothing here</div>'}</div>`;
    $("#newissue").onclick = () => { $("#newform").hidden = !$("#newform").hidden; $("#ni-title").focus(); };
    $("#ni-go").onclick = async () => {
      const d = await act("GITHUB_CREATE_AN_ISSUE", { owner, repo, title: $("#ni-title").value, body: $("#ni-body").value });
      $("#ni-title").value = $("#ni-body").value = "";
      location.hash = `${base}/items/${d.number}`;
    };
    return;
  }
  if (tab === "commits" || tab === "commit") {
    if (tab === "commit" || rest[0] && /^[0-9a-f]{7,40}$/.test(rest[0]) && tab === "commit") return commitView(owner, repo, rest[0], head, R);
    const ref = rest[0];
    const d = await api(`${R}/commits${ref ? `?ref=${encodeURIComponent(ref)}` : ""}`);
    main.innerHTML = head + `
      <div class="filters">Branch <select id="branch">${d.branches.map((b) => `<option ${b.name === (ref || d.default_branch) ? "selected" : ""}>${esc(b.name)}</option>`).join("")}</select></div>
      <div class="card" style="padding:0"><table>${d.commits.map((c) => `
        <tr class="click" onclick="location.hash='${base}/commit/${c.sha}'">
          <td class="mono small"><a>${c.sha.slice(0, 8)}</a></td>
          <td>${esc(c.commit.message.split("\n")[0])}</td>
          <td>${who(c.author?.login || c.commit.author.name)}</td>
          <td class="small muted">${when(c.commit.author.date)}</td></tr>`).join("")}</table></div>`;
    $("#branch").onchange = (e) => (location.hash = `${base}/commits/${encodeURIComponent(e.target.value)}`);
    return;
  }
  if (tab === "code" || tab === "tree" || tab === "blob") {
    if (tab !== "code") rest = rest.slice(1); // drop the ref from tree/<ref>/path
    const path = rest.join("/");
    const t = await api(`${R}/tree?path=${encodeURIComponent(path)}`);
    const crumbs = [`<a href="${base}/code">${esc(repo)}</a>`].concat(rest.map((p, i) =>
      `<a href="${base}/code/${rest.slice(0, i + 1).join("/")}">${esc(p)}</a>`)).join(" / ");
    main.innerHTML = head + `<div style="margin-bottom:8px" class="mono">${crumbs}</div>` + (t.type === "dir"
      ? `<div class="card" style="padding:0"><table>${t.entries.sort((a, b) => (a.type === b.type ? a.name.localeCompare(b.name) : a.type === "dir" ? -1 : 1)).map((e) => `
          <tr class="click" onclick="location.hash='${base}/code/${e.path}'"><td>${e.type === "dir" ? "📁" : "📄"} ${esc(e.name)}</td></tr>`).join("")}</table></div>`
      : `<div class="code">${t.content.split("\n").map((l, i) => `<div><span class="ln">${i + 1}</span>${esc(l)}</div>`).join("")}</div>`);
    return;
  }
  main.innerHTML = head + `<div class="card empty">Unknown page</div>`;
};

function stateBadge(i) {
  if (i.is_pull && i.merged) return pill("merged", "merged");
  return pill(i.state, i.state === "open" ? "open" : "closed");
}

function diffHtml(files) {
  return (files || []).map((f) => `
    <div class="diff"><div class="fh"><b>${esc(f.filename)}</b><span class="muted">${esc(f.status)}</span>
      <span class="ok" style="color:var(--ok)">+${f.additions}</span><span style="color:var(--bad)">−${f.deletions}</span></div>
      <pre>${(f.patch || "").split("\n").map((l) => `<span class="l ${l.startsWith("@@") ? "hunk" : l.startsWith("+") ? "add" : l.startsWith("-") ? "del" : ""}">${esc(l) || " "}</span>`).join("")}</pre></div>`).join("");
}

async function issueView(owner, repo, n, head, R) {
  const d = await api(`${R}/items/${n}`);
  const i = d.issue, pr = d.pull;
  const entries = [
    ...d.comments.map((c) => ({ at: c.created_at, who: c.user.login, kind: "commented", body: c.body })),
    ...(d.reviews || []).map((r) => ({ at: r.submitted_at, who: r.user.login, kind: { APPROVED: "approved", CHANGES_REQUESTED: "requested changes", COMMENTED: "reviewed" }[r.state] || r.state, body: r.body, state: r.state })),
  ].sort((a, b) => a.at.localeCompare(b.at));
  const me = currentActor();
  main.innerHTML = head + `
    <h1>${esc(i.title)} <span class="muted">#${n}</span></h1>
    <div style="margin:6px 0 12px">${stateBadge({ ...i, is_pull: !!pr, merged: pr?.merged })}
      ${who(i.user.login)} opened ${ago(i.created_at)}
      ${pr ? `· <span class="mono small">${esc(pr.head.ref)} → ${esc(pr.base.ref)}</span>` : ""}
      ${pr?.merged ? `· merged by ${who(pr.merged_by?.login)} ${ago(pr.merged_at)}` : ""}
      ${(d.checks || []).map((c) => pill(`${c.name}: ${c.conclusion || c.status}`, c.conclusion === "success" ? "ok" : c.conclusion === "failure" ? "bad" : "warn")).join(" ")}</div>
    <div class="event ${isAgent(i.user.login) ? "agent" : ""}"><div class="h">${who(i.user.login)} <span class="small muted">${when(i.created_at)}</span></div>
      <div class="b md">${md(i.body || "_No description._")}</div></div>
    ${entries.map((e) => `<div class="event ${isAgent(e.who) ? "agent" : ""}"><div class="h">${who(e.who)} <span>${esc(e.kind)}</span>
      <span class="small muted">${when(e.at)}</span>
      ${e.state ? pill(e.state, e.state === "APPROVED" ? "ok" : e.state === "CHANGES_REQUESTED" ? "bad" : "") : ""}</div>
      ${e.body ? `<div class="b md">${md(e.body)}</div>` : ""}</div>`).join("")}
    ${pr ? `<h2>Commits (${d.commits.length})</h2><div class="card" style="padding:0"><table>${d.commits.map((c) => `
        <tr class="click" onclick="location.hash='#/github/${owner}/${repo}/commit/${c.sha}'"><td class="mono small">${c.sha.slice(0, 8)}</td>
        <td>${esc(c.commit.message.split("\n")[0])}</td><td>${who(c.author?.login || c.commit.author.name)}</td>
        <td class="small muted">${when(c.commit.author.date)}</td></tr>`).join("")}</table></div>
      <h2>Files changed (${d.files.length})</h2>${diffHtml(d.files)}` : ""}
    <div class="actbox rw">
      <div class="small muted">Acting as ${who(me)}</div>
      <textarea id="cbody" data-keep="c-${owner}-${repo}-${n}" placeholder="Comment as ${esc(me)}"></textarea>
      <div class="row">
        <button class="primary" data-do="comment">Comment</button>
        ${pr && !pr.merged && i.state === "open" ? `
          <button data-do="APPROVE">Approve</button>
          <button data-do="REQUEST_CHANGES">Request changes</button>
          <select id="mm"><option>merge</option><option>squash</option><option>rebase</option></select>
          <button data-do="merge">Merge</button>` : ""}
        ${!pr?.merged ? `<button class="danger" data-do="${i.state === "open" ? "close" : "reopen"}">${i.state === "open" ? "Close" : "Reopen"}</button>` : ""}
      </div>
    </div>`;
  $$("[data-do]").forEach((b) => b.onclick = async () => {
    const body = $("#cbody").value.trim();
    const k = b.dataset.do;
    if (k === "comment") { if (!body) return; await act("GITHUB_CREATE_AN_ISSUE_COMMENT", { owner, repo, issue_number: n, body }); }
    else if (k === "APPROVE" || k === "REQUEST_CHANGES") await act("GITHUB_CREATE_A_REVIEW_FOR_A_PULL_REQUEST", { owner, repo, pull_number: n, event: k, body });
    else if (k === "merge") await act("GITHUB_MERGE_A_PULL_REQUEST", { owner, repo, pull_number: n, merge_method: $("#mm").value });
    else await act("GITHUB_UPDATE_AN_ISSUE", { owner, repo, issue_number: n, state: k === "close" ? "closed" : "open" });
    $("#cbody").value = "";
  });
}

async function commitView(owner, repo, sha, head, R) {
  const c = await api(`${R}/commit/${sha}`);
  main.innerHTML = head + `
    <h1>${esc(c.commit.message.split("\n")[0])}</h1>
    <pre>${esc(c.commit.message.split("\n").slice(1).join("\n").trim()) || ""}</pre>
    <div style="margin-bottom:10px">${who(c.author?.login || c.commit.author.name)} · ${when(c.commit.author.date)} ·
      <span class="mono small">${c.sha}</span>
      ${(c.checks || []).map((x) => pill(`${x.name}: ${x.conclusion || x.status}`, x.conclusion === "success" ? "ok" : x.conclusion === "failure" ? "bad" : "warn")).join(" ")}</div>
    ${diffHtml(c.files)}`;
}

// ---------- timeline & trace ------------------------------------------------------

function shortSlug(s) {
  return s.replace(/^(GITHUB|SLACK)_/, "").replace(/_(TRIGGER|EVENT)$/, "").toLowerCase().replaceAll("_", " ");
}

function timelineTable(events) {
  if (!events.length) return '<div class="empty">No events</div>';
  return `<table class="tl">${events.map((e) => `
    <tr class="click ${isAgent(e.actor) ? "agent" : ""} ${e.agent_hears ? "" : "unheard"}" onclick="this.classList.toggle('open')">
      <td class="when">${when(e.ts)}</td>
      <td>${pill(e.source)}</td>
      <td class="small">${esc(shortSlug(e.slug))}</td>
      <td>${who(e.actor)}</td>
      <td style="width:55%">${eventLink(e)}<pre class="json">${esc(JSON.stringify(e.payload, null, 1))}</pre></td>
      <td class="small">${!e.agent_hears ? pill("agent not in audience") : e.history ? pill("history") : e.delivered_at ? pill("delivered", "ok") : pill("pending", "warn")}</td>
    </tr>`).join("")}</table>`;
}

function eventLink(e) {
  const s = e.scope || {};
  let href = null;
  if (e.source === "slack" && s.channel) href = `#/slack/${s.channel}/${s.ts || ""}`;
  else if (s.owner && s.repo) {
    const n = s.issue_number || s.pull_number;
    href = n ? `#/github/${s.owner}/${s.repo}/items/${n}` : s.head_sha ? `#/github/${s.owner}/${s.repo}/commit/${s.head_sha}` : `#/github/${s.owner}/${s.repo}/commits/${s.branch || ""}`;
  }
  const text = emojify(esc(e.summary.length > 220 ? e.summary.slice(0, 220) + "…" : e.summary));
  return href ? `<a href="${href}" onclick="event.stopPropagation()">${text}</a>` : text;
}

VIEWS.timeline = async () => {
  const q = new URLSearchParams(location.hash.split("?")[1] || "");
  const source = q.get("source") || "", history = q.get("history") !== "0";
  const { events } = await api(`/timeline?limit=500${source ? `&source=${source}` : ""}&history=${history}`);
  const link = (k, v) => { const p = new URLSearchParams({ source, history: history ? "1" : "0", [k]: v }); return `#/timeline?${p}`; };
  main.innerHTML = `
    <div class="filters"><h1 style="margin-right:12px">Timeline</h1>
      ${["", "github", "slack"].map((s) => `<a class="pill ${s === source ? "ok" : ""}" href="${link("source", s)}">${s || "all apps"}</a>`).join("")}
      <a class="pill ${history ? "ok" : ""}" href="${link("history", history ? "0" : "1")}">${history ? "including history" : "live only"}</a>
      <span class="small muted">Everything that happened in the world, newest first. Faded rows were not sent to the agent. Click a row for its payload.</span></div>
    <div class="card" style="padding:0">${timelineTable(events)}</div>`;
};

function traceTable(calls) {
  if (!calls.length) return '<div class="empty">No tool calls yet</div>';
  return `<table class="tl">${calls.map((c) => `
    <tr class="click ${isAgent(c.actor) ? "agent" : ""}" onclick="this.classList.toggle('open')">
      <td class="when">${when(c.ts)}</td><td>${who(c.actor)}</td>
      <td class="mono small">${esc(c.slug)}</td>
      <td style="width:50%" class="small">${esc(JSON.stringify(c.arguments)).slice(0, 180)}<pre class="json">${esc(JSON.stringify(c.arguments, null, 1))}</pre></td>
      <td>${c.successful ? pill("ok", "ok") : `${pill("error", "bad")} <span class="small err">${esc(c.error)}</span>`}</td></tr>`).join("")}</table>`;
}

VIEWS.trace = async () => {
  const q = new URLSearchParams(location.hash.split("?")[1] || "");
  const actor = q.has("actor") ? q.get("actor") : O.agent;
  const { calls } = await api(`/trace?limit=500${actor ? `&actor=${encodeURIComponent(actor)}` : ""}`);
  main.innerHTML = `
    <div class="filters"><h1 style="margin-right:12px">Trace</h1>
      <a class="pill ${actor === "" ? "ok" : ""}" href="#/trace?actor=">everyone</a>
      ${O.people.map((p) => `<a class="pill ${actor === p.login ? "ok" : ""}" href="#/trace?actor=${p.login}">${esc(p.login)}</a>`).join("")}
      <span class="small muted">Every API call made against the world: what a grader sees.</span></div>
    <div class="card" style="padding:0">${traceTable(calls)}</div>`;
};

// ---------- agent ----------------------------------------------------------------

VIEWS.agent = async () => {
  const { calls } = await api(`/trace?limit=100&actor=${encodeURIComponent(O.agent)}`);
  const { events } = await api(`/timeline?limit=200&history=false`);
  const mine = events.filter((e) => e.actor === O.agent);
  const live = `
    <div class="grid">
      <div class="card"><h2>${who(O.agent)}</h2>
        <div class="stats"><div class="stat"><b>${O.stats.agent_calls}</b><span>tool calls</span></div>
          <div class="stat"><b class="${O.stats.agent_errors ? "err" : ""}">${O.stats.agent_errors}</b><span>errors</span></div>
          <div class="stat"><b>${mine.length}</b><span>visible actions</span></div>
          <div class="stat"><b>${O.stats.pending}</b><span>events awaiting delivery</span></div></div>
        <h2>Webhooks</h2>${O.webhooks.length ? O.webhooks.map((w) => `<div class="mono small">${esc(w.url)}</div>`).join("") :
          `<div class="small muted">None. Point an agent at this world: <code>glicko serve glicko.yaml</code> then <code>glicko subscribe glicko.yaml</code>.</div>`}
      </div>
      <div class="card"><h2>Agent console</h2>
        ${O.agent_ui ? `<a href="${esc(O.agent_ui)}" target="_blank">${esc(O.agent_ui)}</a> <span class="small muted">sessions, transcripts, run controls</span>`
          : READONLY ? `<div class="small muted">The agent's own sessions and transcripts live in the agent and aren't published here.</div>`
          : `<div class="small muted">The agent's own sessions and transcripts live in the agent. Start the world with <code>--agent-ui http://127.0.0.1:9000/ui</code> to show Glicko's console here.</div>`}
      </div>
    </div>
    <h2>What the agent did in the world</h2><div class="card" style="padding:0">${timelineTable(mine)}</div>
    <h2>Its tool calls</h2><div class="card" style="padding:0">${traceTable(calls)}</div>`;
  // The embedded console keeps its own state: only the live part is redrawn on refresh.
  if ($("#agent-live") && (!O.agent_ui || $("#agent-console"))) { $("#agent-live").innerHTML = live; return; }
  main.innerHTML = `<div id="agent-live">${live}</div>` +
    (O.agent_ui ? `<h2>Console</h2><iframe id="agent-console" class="agentui" src="${esc(O.agent_ui)}"></iframe>` : "");
};

// ---------- boot -------------------------------------------------------------------

(async () => {
  await loadOverview();
  lastStats = JSON.stringify([O.stats, O.now, O.webhooks]);
  await render();
  setInterval(() => { if (!document.hidden) refresh(); }, 2500);
})();
