import { expandIPv6 } from "./scan-engine.js";

/**
 * Shared by the three DeskUptime helper workers (worker-headers,
 * worker-quickcheck, worker-redirect-trace).
 *
 * The browser tools on these sites are the only pages that call them. Requests
 * without an Origin (curl, the scheduled check in mahope/deskuptime) are let
 * through: Origin keeps other websites from building on the workers, it is not
 * authentication.
 */
const SITES = new Set([
  "https://eucomplypro.com",
  "https://deskuptime.com",
  "https://auditedwp.pages.dev",
]);
// Cloudflare Pages previews: <hash>.auditedwp.pages.dev
const PREVIEW = /^https:\/\/[a-z0-9-]+\.auditedwp\.pages\.dev$/;

/** Longest redirect chain the helpers follow. */
export const HELPER_MAX_REDIRECTS = 10;

function siteOrigin(request) {
  const origin = request.headers.get("Origin");
  return origin && (SITES.has(origin) || PREVIEW.test(origin)) ? origin : null;
}

export function corsFor(request) {
  const origin = siteOrigin(request);
  return {
    ...(origin ? { "Access-Control-Allow-Origin": origin } : {}),
    "Access-Control-Allow-Methods": "GET, OPTIONS",
    "Access-Control-Allow-Headers": "Content-Type",
    Vary: "Origin",
  };
}

/**
 * An <img> or <script> on another website sends no Origin, but the browser
 * labels it. Following a link to the worker (dest "document") is fine.
 */
function embeddedElsewhere(request) {
  return request.headers.get("Sec-Fetch-Site") === "cross-site"
    && request.headers.get("Sec-Fetch-Dest") !== "document";
}

/** A 403 for a browser call from someone else's website, otherwise null. */
export function refuseOtherSites(request) {
  const foreign = request.headers.get("Origin") ? !siteOrigin(request) : embeddedElsewhere(request);
  if (!foreign) return null;
  return new Response(
    JSON.stringify({ error: "This endpoint only serves the tools on deskuptime.com and eucomplypro.com." }),
    { status: 403, headers: { "Content-Type": "application/json", Vary: "Origin" } });
}

/** One key per visitor. An IPv6 connection owns a whole /64, so that is the visitor. */
function visitorKey(request) {
  const ip = request.headers.get("CF-Connecting-IP") || "unknown";
  const groups = expandIPv6(ip);
  return groups ? groups.slice(0, 4).map(g => g.toString(16)).join(":") : ip;
}

/**
 * A 429 when the visitor has used up the limit in wrangler.toml, otherwise null.
 * Without a working limiter the call goes through: a tool without a limit is
 * better than no tool. The error is logged so it can be noticed.
 */
export async function refuseOverLimit(request, env) {
  try {
    const { success } = await env.LIMIT.limit({ key: visitorKey(request) });
    if (success) return null;
  } catch (e) {
    console.error("Rate limiter unavailable, call let through:", e.message);
    return null;
  }
  const error = "Too many checks in a short time. This is our limit, not a problem with the site. Please wait a minute and try again.";
  // The certificate page only shows sslError.
  return new Response(JSON.stringify({ error, sslError: error, limited: true }), {
    status: 429,
    headers: { ...corsFor(request), "Content-Type": "application/json", "Retry-After": "60" },
  });
}
