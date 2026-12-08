// A-SERVICE shared model -> CSC database. No login: GET returns the DB, POST adds codes.
const MODEL = /^SM-[A-Z0-9]{3,8}$/;
const CSC = /^[A-Z0-9]{3}$/;
const CORS = { "Access-Control-Allow-Origin": "*", "Content-Type": "application/json" };

export default {
  async fetch(req, env) {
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
