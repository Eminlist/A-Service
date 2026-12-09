// A-SERVICE shared worker.
//  /            GET  -> model->CSC database, POST -> add codes (no login)
//  /update/meta GET  -> {stamp, sha256, size, chunks}
//  /update/chunk/N GET -> binary chunk of the new EXE
// With the GH_TOKEN secret (read-only, this repo only) the update is read straight from the
// GitHub Release tagged "app-update" (assets: TelefonDetektoru.exe + update-meta.json), so a
// new release reaches every PC with no Cloudflare upload. Without it, the old KV copy is served.
const MODEL = /^SM-[A-Z0-9]{3,8}$/;
const CSC = /^[A-Z0-9]{3}$/;
const REPO = "Eminlist/A-Service";
const TAG = "app-update";
const CHUNK = 20 * 1024 * 1024;   // must match the size the app expects per chunk index
const CORS = { "Access-Control-Allow-Origin": "*", "Content-Type": "application/json" };

function gh(env, path, extra = {}) {
  return fetch("https://api.github.com/repos/" + REPO + path, {
    redirect: "follow",
    ...extra,
    headers: {
      Authorization: "Bearer " + env.GH_UPDATE_TOKEN,
      "User-Agent": "a-service-worker",
      "X-GitHub-Api-Version": "2022-11-28",
      ...(extra.headers || {}),
    },
  });
}

// Release assets of the update release (cached for 60 s to spare the GitHub API).
async function updateAssets(env) {
  const r = await gh(env, "/releases/tags/" + TAG, { cf: { cacheTtl: 60, cacheEverything: true } });
  if (!r.ok) return null;
  const rel = await r.json();
  const exe = (rel.assets || []).find((a) => a.name === "TelefonDetektoru.exe");
  const meta = (rel.assets || []).find((a) => a.name === "update-meta.json");
  return exe && meta ? { exe, meta } : null;
}

async function updateMeta(env) {
  const a = await updateAssets(env);
  if (!a) return null;
  const r = await gh(env, "/releases/assets/" + a.meta.id, { headers: { Accept: "application/octet-stream" } });
  if (!r.ok) return null;
  const m = await r.json();
  return JSON.stringify({ stamp: m.stamp, sha256: m.sha256, size: a.exe.size, chunks: Math.ceil(a.exe.size / CHUNK) });
}

async function updateChunk(env, n) {
  const a = await updateAssets(env);
  if (!a || n * CHUNK >= a.exe.size) return new Response("", { status: 404 });
  const start = n * CHUNK, end = Math.min(a.exe.size, start + CHUNK) - 1;
  const r = await gh(env, "/releases/assets/" + a.exe.id, {
    headers: { Accept: "application/octet-stream", Range: "bytes=" + start + "-" + end },
  });
  if (!r.ok) return new Response("", { status: 502 });
  return new Response(r.body, { headers: { "Content-Type": "application/octet-stream" } });
}

export default {
  async fetch(req, env) {
    const url = new URL(req.url);
    if (req.method === "GET" && url.pathname === "/update/meta") {
      const live = env.GH_UPDATE_TOKEN ? await updateMeta(env).catch(() => null) : null;
      return new Response(live || (await env.CSC_DB.get("upd_meta")) || "{}", { headers: CORS });
    }
    const m = url.pathname.match(/^\/update\/chunk\/(\d{1,3})$/);
    if (req.method === "GET" && m) {
      if (env.GH_UPDATE_TOKEN) {
        const live = await updateChunk(env, +m[1]).catch(() => null);
        if (live && live.status !== 404 && live.status !== 502) return live;
      }
      const buf = await env.CSC_DB.get("upd_chunk_" + m[1], "arrayBuffer");
      if (!buf) return new Response("", { status: 404 });
      return new Response(buf, { headers: { "Content-Type": "application/octet-stream" } });
    }
    if (url.pathname !== "/") return new Response("{}", { status: 404, headers: CORS });
    if (req.method === "GET") {
      return new Response((await env.CSC_DB.get("db")) || "{}", { headers: CORS });
    }
    if (req.method === "POST") {
      let b;
      try { b = await req.json(); } catch { return new Response('{"error":"json"}', { status: 400, headers: CORS }); }
      if (!MODEL.test(b.model) || !Array.isArray(b.codes)) {
        return new Response('{"error":"format"}', { status: 400, headers: CORS });
      }
      const codes = b.codes.filter((c) => typeof c === "string" && CSC.test(c)).slice(0, 300);
      if (!codes.length) return new Response('{"error":"codes"}', { status: 400, headers: CORS });
      const db = JSON.parse((await env.CSC_DB.get("db")) || "{}");
      db[b.model] = [...new Set([...(db[b.model] || []), ...codes])].sort();
      await env.CSC_DB.put("db", JSON.stringify(db));
      return new Response('{"ok":true}', { headers: CORS });
    }
    return new Response("{}", { status: 405, headers: CORS });
  },
};
