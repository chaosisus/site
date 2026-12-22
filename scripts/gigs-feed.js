// Bundle the last verified calendar as seed.txt for the first CI run.
import seed from "./seed.txt";

const source = "https://codeberg.org/chaosis/site/raw/branch/main/data/gig.json";

export default {
  async fetch(request, env, ctx) {
    const url = new URL(request.url);
    if (url.pathname !== "/gigs.json") return fetch(request);
    if (!["GET", "HEAD"].includes(request.method)) return new Response(null, {status: 405});
    const key = new Request(url.origin + url.pathname + "?worker-cache=v1");
    const cache = caches.default;
    let response = await cache.match(key);
    if (!response?.ok || !response.headers.has("X-Calendar-Source")) {
      let body = seed;
      let origin = "seed";
      try {
        const upstream = await fetch(source, {signal: AbortSignal.timeout(8000)});
        if (!upstream.ok) throw new Error("Codeberg returned " + upstream.status);
        const text = await upstream.text();
        const gigs = JSON.parse(text);
        if (!Array.isArray(gigs) || !gigs.length || !gigs.every(gig =>
          typeof gig.date === "string" && Array.isArray(gig.bands))) {
          throw new Error("Invalid calendar");
        }
        body = text;
        origin = "codeberg";
      } catch (error) {
        console.warn(error.message);
      }
      response = new Response(body, {headers: {
        "Content-Type": "application/json; charset=utf-8",
        "Cache-Control": "public, max-age=60, s-maxage=300",
        "X-Calendar-Source": origin,
        "X-Content-Type-Options": "nosniff"
      }});
      ctx.waitUntil(cache.put(key, response.clone()));
    }
    return request.method === "HEAD" ? new Response(null, response) : response;
  }
};
