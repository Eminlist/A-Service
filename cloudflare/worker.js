// A-SERVICE shared worker.
//  /            GET  -> model->CSC database, POST -> add codes (no login)
//  /update/meta GET  -> {stamp, sha256, size, chunks}
//  /update/chunk/N GET -> binary chunk of the new EXE (written only with wrangler by the owner)
const MODEL = /^SM-[A-Z0-9]{3,8}$/;
const CSC = /^[A-Z0-9]{3}$/;
const CORS = { "Access-Control-Allow-Origin": "*", "Content-Type": "application/json" };

export default {
  async fetch(req, env) {
    const url = new URL(req.url);
    if (req.method === "GET" && url.pathname === "/update/meta") {
      return new Response((await env.CSC_DB.get("upd_meta")) || "{}", { headers: CORS });
    }
    const m = url.pathname.match(/^\/update\/chunk\/(\d{1,3})$/);
    if (req.method === "GET" && m) {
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
