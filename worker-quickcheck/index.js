// DeskUptime Quick Check — live demo worker
// Checks any URL: HTTP status, response time, redirect, HTTPS
import { safeFetch, assertPublicTarget } from '../shared/scan-engine.js';
import { corsFor, refuseOtherSites, refuseOverLimit, HELPER_MAX_REDIRECTS } from '../shared/deskuptime-helpers.js';

const HASH_MAX_MB = 5;

/** Like resp.text(), but gives up on a page that is too large instead of reading on. */
async function readPage(resp) {
  if (!resp.body) return '';
  const reader = resp.body.getReader();
  const decoder = new TextDecoder();
  let text = '';
  let bytes = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) return text + decoder.decode();
    bytes += value.length;
    if (bytes > HASH_MAX_MB * 1024 * 1024) {
      await reader.cancel().catch(() => {});
      throw new Error(`That page is larger than ${HASH_MAX_MB} MB, so it cannot be fingerprinted here.`);
    }
    text += decoder.decode(value, { stream: true });
  }
}

export default {
  async fetch(request, env) {
    const refused = refuseOtherSites(request);
    if (refused) return refused;
    const url = new URL(request.url);

    const corsHeaders = corsFor(request);

    if (request.method === 'OPTIONS') {
      return new Response(null, { status: 204, headers: corsHeaders });
    }
    const limited = await refuseOverLimit(request, env);
    if (limited) return limited;

    const target0 = url.searchParams.get('url');

    // /hash?url= — SHA-256 of the page body, for content-change detection.
    if (url.pathname === '/hash') {
      const target = target0;
      if (!target) return new Response(
        JSON.stringify({ error: 'Missing ?url= parameter. Usage: /hash?url=https://example.com' }),
        { status: 400, headers: { ...corsHeaders, 'Content-Type': 'application/json' } });
      if (!/^https?:\/\//i.test(target)) return new Response(
        JSON.stringify({ error: 'URL must start with http:// or https://' }),
        { status: 400, headers: { ...corsHeaders, 'Content-Type': 'application/json' } });

      try {
        const startH = Date.now();
        const { resp, url: finalUrl } = await safeFetch(target, {
          maxRedirects: HELPER_MAX_REDIRECTS,
          strictDns: true,
          timeout: 30_000, // also covers reading the body below
          headers: { 'User-Agent': 'Mozilla/5.0 (compatible; DeskuptimeHash/1.0)' },
        });
        const body = await readPage(resp);
        const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(body));
        const hex = [...new Uint8Array(digest)].map(b => b.toString(16).padStart(2, '0')).join('');
        return new Response(JSON.stringify({
          url: target,
          finalUrl,
          status: resp.status,
          checkedAt: new Date().toISOString(),
          responseMs: Date.now() - startH,
          contentBytes: body.length,
          sha256: hex,
        }, null, 2), { headers: { ...corsHeaders, 'Content-Type': 'application/json' } });
      } catch (e) {
        return new Response(JSON.stringify({ url: target, error: e.message }, null, 2),
          { status: 502, headers: { ...corsHeaders, 'Content-Type': 'application/json' } });
      }
    }

    const target = url.searchParams.get('url');
    if (!target) {
      return new Response(
        JSON.stringify({ error: 'Missing ?url= parameter. Usage: /check?url=https://example.com' }),
        { status: 400, headers: { ...corsHeaders, 'Content-Type': 'application/json' } }
      );
    }

    // Basic validation — must be http or https
    if (!/^https?:\/\//i.test(target)) {
      return new Response(
        JSON.stringify({ error: 'URL must start with http:// or https://' }),
        { status: 400, headers: { ...corsHeaders, 'Content-Type': 'application/json' } }
      );
    }

    const start = Date.now();
    const result = {
      url: target,
      checkedAt: new Date().toISOString(),
      https: target.startsWith('https://'),
      responseMs: 0,
      status: null,
      statusText: null,
      redirected: false,
      finalUrl: null,
      error: null,
      headers: {},
    };

    try {
      const { resp, url: finalUrl, chain, fetchMs } = await safeFetch(target, {
        method: 'HEAD',
        maxRedirects: HELPER_MAX_REDIRECTS,
        strictDns: true,
        headers: { 'User-Agent': 'DeskuptimeQuickCheck/1.0' },
      });

      result.responseMs = fetchMs;
      result.status = resp.status;
      result.statusText = resp.statusText;
      result.redirected = chain.length > 0;
      result.finalUrl = finalUrl;

      // Relevant response headers
      const interesting = ['server', 'content-type', 'content-length', 'x-frame-options',
        'strict-transport-security', 'x-content-type-options'];
      for (const h of interesting) {
        const val = resp.headers.get(h);
        if (val) result.headers[h] = val;
      }
    } catch (e) {
      result.error = e.message;
      result.responseMs = Date.now() - start;
    }

    // SSL expiry via Certificate Transparency logs (crt.sh) — no key needed.
    // The newest logged leaf certificate for the host is effectively the
    // currently-served one; browsers require CT logging, so this tracks
    // renewals within minutes.
    if (target.startsWith('https://')) {
      try {
        // Throws for a private name, which must not be passed on to the log.
        const host = (await assertPublicTarget(target, undefined, { strictDns: true })).hostname;
        const cr = await fetch(
          `https://api.certspotter.com/v1/issuances?domain=${encodeURIComponent(host)}&include_subdomains=false&exclude_expired=true`,
          { headers: { 'User-Agent': 'DeskuptimeQuickCheck/1.0' }, signal: AbortSignal.timeout(10_000) }
        );
        if (cr.ok) {
          const entries = await cr.json();
          const now = Date.now();
          let best = null;
          for (const e of entries) {
            if (e.revoked) continue;
            const t = Date.parse(e.not_after);
            if (!isNaN(t) && (!best || t > best.t)) best = { t };
          }
          if (best) result.sslDaysRemaining = Math.floor((best.t - now) / 86400000);
          if (best) result.sslExpiresAt = new Date(best.t).toISOString().slice(0, 10);
        } else if (cr.status === 429) {
          result.sslError = 'Certificate log lookup rate-limited, try again shortly.';
        }
      } catch (e) {
        // non-fatal — SSL data is best-effort
      }
    }

    return new Response(JSON.stringify(result, null, 2), {
      headers: { ...corsHeaders, 'Content-Type': 'application/json' },
    });
  }
};