// Fixed workers.dev front door for the weekly report app.
// Forwards every request to the app's current Cloudflare quick-tunnel
// address (env.ORIGIN), which start-pilot.ps1 updates after each restart.

const OFFLINE_PAGE = `<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Weekly reports - offline</title>
<style>body{font:16px/1.5 system-ui,Segoe UI,Arial,sans-serif;background:#f4f6f9;color:#1b2433;margin:0}
main{max-width:440px;margin:15vh auto;padding:24px;background:#fff;border:1px solid #dde3eb;border-radius:10px}
@media(prefers-color-scheme:dark){body{background:#12161d;color:#e6eaf0}main{background:#1b212b;border-color:#2f3846}}</style>
</head><body><main><h1>Back soon</h1>
<p>The weekly report system is offline for a moment
(the office computer may be restarting). Please try again in a few minutes.</p>
<p>Your saved work is safe.</p></main></body></html>`;

function offline() {
  return new Response(OFFLINE_PAGE, {
    status: 503,
    headers: { "content-type": "text/html; charset=utf-8", "retry-after": "120" },
  });
}

export default {
  async fetch(request, env) {
    if (!env.ORIGIN) return offline();
    const origin = new URL(env.ORIGIN);
    const target = new URL(request.url);
    target.protocol = origin.protocol;
    target.host = origin.host;

    let response;
    try {
      response = await fetch(new Request(target.toString(), request), { redirect: "manual" });
    } catch (err) {
      return offline();
    }
    // 530 / 502 / 503 / 1033 = tunnel down or app not running.
    if ([502, 503, 530].includes(response.status) &&
        (response.headers.get("server") || "").toLowerCase() === "cloudflare") {
      return offline();
    }

    const location = response.headers.get("location");
    if (location && location.startsWith(origin.origin)) {
      const headers = new Headers(response.headers);
      headers.set("location", location.slice(origin.origin.length) || "/");
      return new Response(response.body, { status: response.status, headers });
    }
    return response;
  },
};
