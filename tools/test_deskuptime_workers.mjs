/**
 * Regression tests for the three DeskUptime helper workers
 * (worker-headers, worker-quickcheck, worker-redirect-trace).
 *
 *   node tools/test_deskuptime_workers.mjs
 *
 * Each worker fetches an address the visitor typed in. These tests hold them to
 * the same rule as the scanner: every hop is validated before it is requested.
 * They also pin what the pages on eucomplypro.com and deskuptime.com read from
 * the answers, so the guard cannot quietly break the tools.
 *
 * No dependencies, no network: fetch is stubbed, including DNS over HTTPS.
 */

import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";

import headers from "../worker-headers/index.js";
import quickcheck from "../worker-quickcheck/index.js";
import trace from "../worker-redirect-trace/index.js";

let passed = 0;
const failures = [];

async function test(name, fn) {
  try {
    await fn();
    passed++;
  } catch (e) {
    failures.push(`${name}: ${e && e.message}`);
  }
}

const ENDPOINTS = [
  ["headers", headers, "/"],
  ["quickcheck", quickcheck, "/check"],
  ["quickcheck /hash", quickcheck, "/hash"],
  ["redirect-trace", trace, "/trace"],
];

const redirect = (location, status = 302) => () => new Response(null, { status, headers: { location } });
const page = (body = "hello", extra = {}) => () =>
  new Response(body, { status: 200, headers: { "Content-Type": "text/html", ...extra } });

/**
 * Stub fetch. `sites` maps URL -> () => Response, `dns` maps host -> A record,
 * `dns6` host -> AAAA record, `noDns` lists "A host" lookups that time out.
 * `redirect: "follow"` is emulated, because that is how the runtime reaches a
 * private address without the worker ever seeing the hop.
 */
function stub(sites = {}, { dns = {}, dns6 = {}, noDns = [], dnsDelay = 0 } = {}) {
  const requested = [];
  const certLookups = [];
  const saved = globalThis.fetch;
  globalThis.fetch = async (input, init = {}) => {
    let url = new URL(String(input)).href;
    const { hostname, searchParams } = new URL(url);
    if (hostname === "cloudflare-dns.com") {
      if (dnsDelay) await new Promise(r => setTimeout(r, dnsDelay));
      const [lookup, host] = [searchParams.get("type"), searchParams.get("name")];
      if (noDns.includes(`${lookup} ${host}`)) throw new DOMException("timed out", "TimeoutError");
      const data = (lookup === "A" ? dns : dns6)[host];
      return Response.json({ Status: 0, Answer: data ? [{ type: lookup === "A" ? 1 : 28, data }] : [] });
    }
    if (hostname === "api.certspotter.com") {
      certLookups.push(searchParams.get("domain"));
      assert.ok(init.signal instanceof AbortSignal, "the certificate lookup has no time limit");
      return Response.json([{ not_after: new Date(Date.now() + 40.5 * 86400000).toISOString() }]);
    }
    let redirected = false;
    for (let hop = 0; hop <= 20; hop++) {
      requested.push({ url, method: init.method || "GET", signal: init.signal });
      const resp = sites[url] ? sites[url]() : new Response("internal", { status: 200 });
      const location = resp.headers.get("location");
      if (init.redirect !== "manual" && location && resp.status >= 300 && resp.status < 400) {
        url = new URL(location, url).href;
        redirected = true;
        continue;
      }
      Object.defineProperty(resp, "url", { value: url });
      Object.defineProperty(resp, "redirected", { value: redirected });
      return resp;
    }
    throw new TypeError("Too many redirects.");
  };
  return {
    requested,
    certLookups,
    urls: () => requested.map(r => r.url),
    restore: () => { globalThis.fetch = saved; },
  };
}

const call = (worker, path, target, init = {}, env = { LIMIT: { limit: async () => ({ success: true }) } }) =>
  worker.fetch(new Request(`https://helper.test${path}?url=${encodeURIComponent(target)}`, init), env);

/** The error text, wherever this worker reports it. */
const errorOf = d => d.error || (d.hops || []).map(h => h.error).find(Boolean);

/* -------------------------------------------------------------- SSRF guard */

const PRIVATE_TARGETS = [
  "http://127.0.0.1/", "http://10.0.0.5/", "http://192.168.1.1/", "http://172.16.0.1/",
  "http://169.254.169.254/latest/meta-data/", "http://100.64.0.1/", "http://[::1]/",
  "http://[::ffff:127.0.0.1]/", "http://2130706433/", "http://0x7f.0.0.1/",
  "http://localhost/", "http://printer.local/",
];

for (const [name, worker, path] of ENDPOINTS) {
  await test(`${name}: a private address is refused without being requested`, async () => {
    for (const target of PRIVATE_TARGETS) {
      const s = stub();
      try {
        const d = await (await call(worker, path, target)).json();
        assert.deepEqual(s.urls(), [], `${target} was requested`);
        assert.match(errorOf(d) || "", /not a public website/, target);
      } finally { s.restore(); }
    }
  });

  await test(`${name}: a redirect into a private network stops at the hop before it`, async () => {
    for (const inner of ["http://127.0.0.1/admin", "http://169.254.169.254/latest/meta-data/", "http://[::1]/"]) {
      const s = stub({ "https://evil.example/": redirect("https://evil.example/2"), "https://evil.example/2": redirect(inner) });
      try {
        const d = await (await call(worker, path, "https://evil.example/")).json();
        assert.deepEqual(s.urls(), ["https://evil.example/", "https://evil.example/2"], inner);
        assert.match(errorOf(d) || "", /not a public website/, inner);
      } finally { s.restore(); }
    }
  });

  await test(`${name}: a public name that resolves to a private address is refused, first hop and later`, async () => {
    // Unique names per endpoint: the DNS answer is cached per isolate.
    const slug = name.replace(/\W+/g, "-");
    const direct = `rebind-${slug}.example`;
    const later = `later-${slug}.example`;
    const s = stub(
      { "https://ok.example/": redirect(`https://${later}/`) },
      { dns: { [direct]: "10.0.0.7", [later]: "127.0.0.1" } },
    );
    try {
      const a = await (await call(worker, path, `https://${direct}/`)).json();
      assert.deepEqual(s.urls(), []);
      assert.match(errorOf(a) || "", /private address/);
      const b = await (await call(worker, path, "https://ok.example/")).json();
      assert.deepEqual(s.urls(), ["https://ok.example/"]);
      assert.match(errorOf(b) || "", /private address/);
    } finally { s.restore(); }
  });
}

for (const [name, worker, path] of ENDPOINTS) {
  await test(`${name}: a private answer counts even when the other lookup is slow, and no answer is no pass`, async () => {
    const slug = name.replace(/\W+/g, "-");
    const [a, b, c, d] = ["six", "slow6", "slow4", "silent"].map(x => `${x}-${slug}.example`);
    const s = stub({}, {
      dns: { [b]: "127.0.0.1" },
      dns6: { [a]: "fd00::1", [c]: "::1" },
      noDns: [`AAAA ${b}`, `A ${c}`, `A ${d}`, `AAAA ${d}`],
    });
    try {
      for (const host of [a, b, c]) {
        assert.match(errorOf(await (await call(worker, path, `https://${host}/`)).json()) || "", /private address/, host);
      }
      const silent = errorOf(await (await call(worker, path, `https://${d}/`)).json());
      assert.match(silent || "", /could not be looked up/);
      assert.deepEqual(s.urls(), []);
      assert.deepEqual(s.certLookups, []);
    } finally { s.restore(); }
  });
}

await test("a failed lookup is not remembered: the next try can succeed", async () => {
  const site = { "https://retry.example/": page() };
  const down = stub(site, { noDns: ["A retry.example", "AAAA retry.example"] });
  try { assert.equal((await call(headers, "/", "https://retry.example/")).status, 502); } finally { down.restore(); }
  const up = stub(site);
  try { assert.equal((await call(headers, "/", "https://retry.example/")).status, 200); } finally { up.restore(); }
});

await test("quickcheck: a refused name is not passed on to the certificate log", async () => {
  const s = stub({}, { dns: { "cert-intern.example": "10.0.0.7" } });
  try {
    await call(quickcheck, "/check", "https://intern.corp/");
    await call(quickcheck, "/check", "https://cert-intern.example/");
    assert.deepEqual(s.certLookups, []);
  } finally { s.restore(); }
});

await test("quickcheck: a redirect to a refused address does not cost the site its certificate data", async () => {
  const s = stub({ "https://vpn.example/": redirect("http://10.0.0.5/") });
  try {
    const d = await (await call(quickcheck, "/check", "https://vpn.example/")).json();
    assert.match(d.error, /not a public website/);
    assert.equal(d.sslDaysRemaining, 40);
  } finally { s.restore(); }
});

for (const [name, worker, path] of ENDPOINTS) {
  await test(`${name}: every request has a time limit`, async () => {
    const s = stub({ "https://a.example/": redirect("https://a.example/2"), "https://a.example/2": page() });
    try {
      await call(worker, path, "https://a.example/");
      assert.equal(s.requested.length, 2);
      for (const r of s.requested) assert.ok(r.signal instanceof AbortSignal, r.url);
    } finally { s.restore(); }
  });
}

/* -------------------------------------------------- what the pages rely on */

await test("quickcheck: a site that is down still gets certificate data", async () => {
  const s = stub({ "https://down.example/": () => { throw new TypeError("connection refused"); } });
  try {
    const d = await (await call(quickcheck, "/", "https://down.example/")).json();
    assert.equal(d.error, "connection refused");
    assert.equal(d.sslDaysRemaining, 40);
  } finally { s.restore(); }
});

const SITE = {
  "http://shop.example/": redirect("https://shop.example/", 301),
  "https://shop.example/": redirect("/en/", 302),
  "https://shop.example/en/": page("welcome æøå", {
    server: "nginx", "strict-transport-security": "max-age=1", "x-frame-options": "DENY",
  }),
};

await test("quickcheck: an ordinary redirect is followed with HEAD and reported", async () => {
  const s = stub(SITE);
  try {
    const r = await call(quickcheck, "/check", "http://shop.example/");
    const d = await r.json();
    assert.equal(r.status, 200);
    assert.equal(d.error, null);
    assert.equal(d.status, 200);
    assert.equal(d.redirected, true);
    assert.equal(d.finalUrl, "https://shop.example/en/");
    assert.equal(d.headers.server, "nginx");
    assert.deepEqual(s.requested.map(x => x.method), ["HEAD", "HEAD", "HEAD"]);
  } finally { s.restore(); }
});

await test("quickcheck: a page without redirects says so, and still gets certificate data", async () => {
  const s = stub(SITE);
  try {
    const d = await (await call(quickcheck, "/", "https://shop.example/en/")).json();
    assert.equal(d.redirected, false);
    assert.equal(d.finalUrl, "https://shop.example/en/");
    assert.equal(d.https, true);
    assert.equal(d.sslDaysRemaining, 40);
  } finally { s.restore(); }
});

await test("quickcheck /hash: same fingerprint as before, of the final page", async () => {
  const s = stub(SITE);
  try {
    const d = await (await call(quickcheck, "/hash", "http://shop.example/")).json();
    assert.equal(d.sha256, createHash("sha256").update("welcome æøå").digest("hex"));
    assert.equal(d.finalUrl, "https://shop.example/en/");
    assert.equal(d.contentBytes, "welcome æøå".length);
    assert.equal(d.status, 200);
  } finally { s.restore(); }
});

await test("headers: the grade is read from the final page", async () => {
  const s = stub(SITE);
  try {
    const d = await (await call(headers, "/", "http://shop.example/")).json();
    assert.equal(d.url, "https://shop.example/en/");
    assert.equal(d.https, true);
    assert.equal(d.finalStatus, 200);
    assert.equal(d.score, 2);
    assert.equal(d.grade, "C");
  } finally { s.restore(); }
});

await test("redirect-trace: every hop of an ordinary chain is listed", async () => {
  const s = stub(SITE);
  try {
    const d = await (await call(trace, "/trace", "http://shop.example/")).json();
    assert.equal(d.hopCount, 3);
    assert.deepEqual(d.hops.map(h => h.status), [301, 302, 200]);
    assert.equal(d.hops[0].redirectTo, "https://shop.example/");
    assert.equal(d.finalUrl, "https://shop.example/en/");
    assert.equal(d.finalStatus, 200);
    assert.equal(d.allHttps, false);
  } finally { s.restore(); }
});

await test("redirect-trace: a loop still ends after ten hops with the note", async () => {
  const s = stub({ "https://loop.example/": redirect("https://loop.example/") });
  try {
    const d = await (await call(trace, "/trace", "https://loop.example/")).json();
    assert.equal(s.requested.length, 10);
    assert.match(d.hops.at(-1).note, /Redirect limit reached/);
  } finally { s.restore(); }
});

await test("quickcheck and headers: ten redirects are fine, an endless chain is not", async () => {
  const chain = {};
  for (let i = 0; i < 10; i++) chain[`https://chain.example/${i}`] = redirect(`/${i + 1}`);
  chain["https://chain.example/10"] = page();
  chain["https://loop.example/"] = redirect("https://loop.example/");
  for (const [name, worker, path] of ENDPOINTS.slice(0, 3)) {
    const s = stub(chain);
    try {
      const ok = await (await call(worker, path, "https://chain.example/0")).json();
      assert.ok(!ok.error, `${name}: ${ok.error}`);
      const loop = await (await call(worker, path, "https://loop.example/")).json();
      assert.match(loop.error || "", /redirect/i, name);
    } finally { s.restore(); }
  }
});

await test("the reported response time does not include our own DNS lookups", async () => {
  for (const [name, worker, path, ms] of [
    ["quickcheck", quickcheck, "/check", d => d.responseMs],
    ["headers", headers, "/", d => d.responseMs],
    ["redirect-trace", trace, "/trace", d => Math.max(...d.hops.map(h => h.responseMs))],
  ]) {
    const a = `${name}-dns-a.example`;
    const b = `${name}-dns-b.example`;
    const s = stub({ [`https://${a}/`]: redirect(`https://${b}/`), [`https://${b}/`]: page() }, { dnsDelay: 150 });
    try {
      const d = await (await call(worker, path, `https://${a}/`)).json();
      assert.ok(ms(d) < 100, `${name}: ${ms(d)} ms`);
    } finally { s.restore(); }
  }
});

/* --------------------------------------------- who may call from a browser */

const OUR_SITES = [
  "https://eucomplypro.com", "https://deskuptime.com",
  "https://auditedwp.pages.dev", "https://abc123.auditedwp.pages.dev",
];
const OTHER_SITES = [
  "https://evil.example", "http://eucomplypro.com", "https://eucomplypro.com.evil.example",
  "https://evil-auditedwp.pages.dev", "https://a.b.auditedwp.pages.dev", "null",
];

for (const [name, worker, path] of ENDPOINTS) {
  await test(`${name}: our own sites may read the answer`, async () => {
    for (const origin of OUR_SITES) {
      const s = stub(SITE);
      try {
        for (const target of ["https://shop.example/en/", ""]) {
          const r = await call(worker, path, target, { headers: { Origin: origin } });
          assert.equal(r.status, target ? 200 : 400);
          assert.equal(r.headers.get("access-control-allow-origin"), origin);
          assert.match(r.headers.get("vary") || "", /origin/i);
        }
        const pre = await call(worker, path, "", { method: "OPTIONS", headers: { Origin: origin } });
        assert.equal(pre.status, 204);
        assert.equal(pre.headers.get("access-control-allow-origin"), origin);
      } finally { s.restore(); }
    }
  });

  await test(`${name}: other websites are turned away before anything is fetched`, async () => {
    for (const origin of OTHER_SITES) {
      const s = stub(SITE);
      try {
        const r = await call(worker, path, "https://shop.example/en/", { headers: { Origin: origin } });
        assert.equal(r.status, 403, origin);
        assert.equal(r.headers.get("access-control-allow-origin"), null, origin);
        assert.deepEqual(s.urls(), [], origin);
      } finally { s.restore(); }
    }
  });

  await test(`${name}: a call without an Origin still works (DeskUptime's own monitoring)`, async () => {
    const s = stub(SITE);
    try {
      const r = await call(worker, path, "https://shop.example/en/");
      assert.equal(r.status, 200);
    } finally { s.restore(); }
  });
}

/* ------------------------------------------------------------------ limits */

/** The rate limit binding: `limit` calls per key, and a list of the keys used. */
function limiter(limit) {
  const keys = [];
  return {
    keys,
    limit: async ({ key }) => {
      keys.push(key);
      return { success: keys.filter(k => k === key).length <= limit };
    },
  };
}
const from = (ip, extra = {}) => ({ headers: { "CF-Connecting-IP": ip, ...extra } });

for (const [name, worker, path] of ENDPOINTS) {
  await test(`${name}: a visitor over the limit gets an answer the page can show, and nothing is fetched`, async () => {
    const LIMIT = limiter(2);
    const s = stub(SITE);
    try {
      const visit = ip => call(worker, path, "https://shop.example/en/", from(ip, { Origin: OUR_SITES[0] }), { LIMIT });
      assert.equal((await visit("198.51.100.7")).status, 200);
      assert.equal((await visit("198.51.100.7")).status, 200);
      const before = s.requested.length;
      const r = await visit("198.51.100.7");
      assert.equal(r.status, 429);
      assert.equal(s.requested.length, before);
      assert.equal(r.headers.get("retry-after"), "60");
      assert.equal(r.headers.get("access-control-allow-origin"), OUR_SITES[0]);
      const d = await r.json();
      assert.match(d.error, /Too many checks.*wait a minute/i);
      assert.equal(d.sslError, d.error); // the certificate page reads this field only
      assert.equal(d.limited, true);
      assert.equal((await visit("198.51.100.8")).status, 200, "another visitor is not affected");
    } finally { s.restore(); }
  });

  await test(`${name}: a missing or failing limiter does not take the tool down`, async () => {
    const s = stub(SITE);
    const log = console.error;
    const logged = [];
    console.error = (...a) => logged.push(a.join(" "));
    try {
      for (const env of [undefined, {}, { LIMIT: { limit: async () => { throw new Error("limiter down"); } } }]) {
        const req = new Request(`https://helper.test${path}?url=https://shop.example/en/`, from("198.51.100.7"));
        assert.equal((await worker.fetch(req, env)).status, 200);
      }
      assert.equal(logged.length, 3, "each case leaves a trace in the log");
    } finally { console.error = log; s.restore(); }
  });

  await test(`${name}: preflights and refused websites do not use up the limit`, async () => {
    const LIMIT = limiter(1);
    const s = stub(SITE);
    try {
      await call(worker, path, "", { method: "OPTIONS", ...from("198.51.100.7", { Origin: OUR_SITES[0] }) }, { LIMIT });
      await call(worker, path, "https://shop.example/en/", from("198.51.100.7", { Origin: OTHER_SITES[0] }), { LIMIT });
      assert.deepEqual(LIMIT.keys, []);
    } finally { s.restore(); }
  });

  await test(`${name}: another website cannot spend its visitors' calls without an Origin`, async () => {
    const s = stub(SITE);
    try {
      const embed = { "Sec-Fetch-Site": "cross-site", "Sec-Fetch-Dest": "image" };
      assert.equal((await call(worker, path, "https://shop.example/en/", { headers: embed })).status, 403);
      assert.deepEqual(s.urls(), []);
      const link = { "Sec-Fetch-Site": "cross-site", "Sec-Fetch-Dest": "document" };
      assert.equal((await call(worker, path, "https://shop.example/en/", { headers: link })).status, 200);
    } finally { s.restore(); }
  });
}

await test("one IPv6 connection is one visitor, whatever address it picks", async () => {
  const LIMIT = limiter(100);
  const s = stub(SITE);
  try {
    for (const ip of ["2001:db8:1:2::1", "2001:db8:1:2:ffff:1:2:3", "2001:db8:1:3::1", "198.51.100.7"]) {
      await call(headers, "/", "https://shop.example/en/", from(ip), { LIMIT });
    }
    assert.equal(LIMIT.keys[0], LIMIT.keys[1]);
    assert.equal(new Set(LIMIT.keys).size, 3);
  } finally { s.restore(); }
});

await test("quickcheck /hash: a page up to 5 MB is fingerprinted, a larger one is stopped while reading", async () => {
  const MB = 1024 * 1024;
  let pulled = 0;
  let cancelled = false;
  const body = size => () => {
    pulled = 0;
    return new Response(new ReadableStream({
      pull(c) {
        if (pulled >= size) return c.close();
        c.enqueue(new Uint8Array(MB).fill(97));
        pulled += MB;
      },
      cancel() { cancelled = true; },
    }));
  };
  const s = stub({ "https://big.example/5": body(5 * MB), "https://big.example/500": body(500 * MB) });
  try {
    const ok = await (await call(quickcheck, "/hash", "https://big.example/5")).json();
    assert.equal(ok.contentBytes, 5 * MB);
    assert.equal(ok.sha256, createHash("sha256").update("a".repeat(5 * MB)).digest("hex"));
    const r = await call(quickcheck, "/hash", "https://big.example/500");
    assert.equal(r.status, 502);
    assert.match((await r.json()).error, /larger than 5 MB/);
    assert.ok(pulled <= 8 * MB, `${pulled / MB} MB was read`);
    assert.ok(cancelled);
  } finally { s.restore(); }
});

await test("quickcheck /hash: characters split between two chunks give the same fingerprint", async () => {
  const bytes = new TextEncoder().encode("\ufeffpris 5 € æøå");
  const s = stub({ "https://split.example/": () => new Response(new ReadableStream({
    start(c) { for (const b of bytes) c.enqueue(Uint8Array.of(b)); c.close(); },
  })) });
  try {
    const d = await (await call(quickcheck, "/hash", "https://split.example/")).json();
    const text = await new Response(bytes).text(); // how the fingerprint was made before
    assert.equal(d.sha256, createHash("sha256").update(text).digest("hex"));
    assert.equal(d.contentBytes, text.length);
  } finally { s.restore(); }
});

await test("quickcheck /hash: the time limit is 30 seconds", async () => {
  const saved = AbortSignal.timeout;
  const limits = [];
  AbortSignal.timeout = ms => { limits.push(ms); return saved.call(AbortSignal, ms); };
  const s = stub(SITE);
  try {
    await call(quickcheck, "/hash", "https://shop.example/en/");
    assert.equal(Math.max(...limits), 30_000);
  } finally { s.restore(); AbortSignal.timeout = saved; }
});

await test("each worker is configured with its own limiter and a CPU limit", () => {
  const ids = new Set();
  for (const [dir, cpu] of [["worker-headers", 100], ["worker-quickcheck", 500], ["worker-redirect-trace", 100]]) {
    // Keys below [env.…] do not apply to a plain `wrangler deploy`.
    const toml = readFileSync(new URL(`../${dir}/wrangler.toml`, import.meta.url), "utf8").split("[env.")[0];
    assert.match(toml, new RegExp(`\\[limits\\]\\ncpu_ms = ${cpu}\\n`), dir);
    const m = toml.match(/\[\[ratelimits\]\]\nname = "LIMIT"\nnamespace_id = "(\d+)"\nsimple = \{ limit = 60, period = 60 \}/);
    assert.ok(m, `${dir}: no limiter`);
    ids.add(m[1]);
  }
  assert.equal(ids.size, 3);
});

/* ------------------------------------------------------------------ report */

console.log(`${passed} DeskUptime worker checks passed`);
if (failures.length) {
  for (const f of failures) console.error("FAIL " + f);
  console.error(`${failures.length} failed`);
  process.exit(1);
}
