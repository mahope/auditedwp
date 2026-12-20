#!/usr/bin/env node
// Kør den analytics-tag, der faktisk ligger i den publicerede side, i en
// stubbet DOM, og fortæl hvad den sender.
//
// Det her findes, fordi taggen *ser* rigtig ud og alligevel kan sende intet
// eller sende for meget: Umami sender hele querystrengen, og trackeren har
// ingen kø før den er hentet. Siden har derfor tre dele, der skal virke
// sammen, og som ingen af dem kan dømmes ud fra kilden alene:
//
//   1. det indlejrede script, der definerer `umamiBeforeSend`,
//   2. den rigtige tracker (`tools/fixtures/umami-tracker.js`, optaget
//      uændret fra stats.mahoje.dk/s.js) med sidens egne data-attributter,
//   3. hændelsesfilen `assets/site-events.js`.
//
// Uden denne måling er en tag, der sender intet (eller et token i en
// querystreng), identisk med en side ingen besøger — og det er umuligt at
// skelne de to fra en rapport, der siger 0 besøgende.
//
// Kørsel:
//   node tools/analytics_probe.mjs <side.html> <tracker.js> <site-events.js>
//
// Printer én JSON-linje på stdout. Fejler hvis siden ikke har nogen
// analytics-tag — den skal findes, ikke antages.

import { readFileSync } from "node:fs";
import vm from "node:vm";

const [pagePath, trackerPath, eventsPath] = process.argv.slice(2);
if (!pagePath || !trackerPath || !eventsPath) {
  process.stderr.write("brug: analytics_probe.mjs <side.html> <tracker.js> <site-events.js>\n");
  process.exit(2);
}

const html = readFileSync(pagePath, "utf8");
const tag = html.match(/<script\b[^>]*\bsrc="(https:\/\/stats\.[^"]+\/s\.js)"[^>]*>/i);
if (!tag) {
  process.stdout.write(JSON.stringify({ fejl: "ingen analytics-tag i siden", src: null }) + "\n");
  process.exit(3);
}
const src = tag[1];
const attrs = Object.fromEntries([...tag[0].matchAll(/\b(data-[\w-]+)="([^"]*)"/g)].map((m) => [m[1], m[2]]));
// Inline-scripts i den rækkefølge de står, men kun dem foran trackeren: det er dem
// der er defineret, når den læser sin konfiguration.
const beforeTracker = html.slice(0, html.indexOf(tag[0]));
const inline = [...beforeTracker.matchAll(/<script(?![^>]*\bsrc=)[^>]*>([\s\S]*?)<\/script>/gi)]
  .map((m) => m[1])
  .filter((code) => /umamiBeforeSend/.test(code));

const tracker = readFileSync(trackerPath, "utf8");
const events = readFileSync(eventsPath, "utf8");

const SECRET_QUERY = "token=SECRET-QUERY-123";
const SECRET_REFERRER_QUERY = "code=SECRET-REFERRER-456";

const settle = () => new Promise((resolve) => setTimeout(resolve, 5));

async function run({ hostname }) {
  const sent = [];
  const timers = [];
  const documentListeners = {};
  const origin = `https://${hostname}`;
  const href = `${origin}/scan/?${SECRET_QUERY}&utm_source=news#frag`;
  const history = { pushState() {}, replaceState() {} };
  const document_ = {
    currentScript: {
      src,
      getAttribute: (name) => (name in attrs ? attrs[name] : null),
    },
    referrer: `https://example.org/a/b?${SECRET_REFERRER_QUERY}`,
    title: "Scan",
    readyState: "complete",
    visibilityState: "visible",
    prerendering: false,
    addEventListener(type, fn) {
      (documentListeners[type] ||= []).push(fn);
    },
    querySelectorAll: () => [],
    querySelector: () => null,
  };
  const sandbox = {
    document: document_,
    location: { href, hostname, host: hostname, origin, pathname: "/scan/", search: `?${SECRET_QUERY}`, hash: "#frag" },
    history,
    screen: { width: 1920, height: 1080 },
    navigator: { language: "en-US", userAgent: "Mozilla/5.0 (Macintosh) Chrome/140" },
    localStorage: { getItem: () => null },
    performance: { getEntriesByType: () => [] },
    addEventListener() {},
    removeEventListener() {},
    setTimeout: (fn) => timers.push(fn),
    clearTimeout() {},
    setInterval: () => 0,
    clearInterval() {},
    fetch: (url, options) => {
      sent.push({ url, body: options && options.body });
      return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({}) });
    },
    console: { warn() {}, log() {}, error() {} },
    URL,
    URLSearchParams,
    TextEncoder,
  };
  sandbox.window = sandbox;
  sandbox.self = sandbox;
  sandbox.top = sandbox;
  sandbox.globalThis = sandbox;
  vm.createContext(sandbox);
  try {
    for (const code of [...inline, tracker, events]) vm.runInContext(code, sandbox);
    await settle();
    // Et klik på et udgående link, som en browser ville levere det til lytterne.
    const link = { tagName: "A", href: "https://github.com/mahope/auditedwp", host: "github.com", parentNode: null };
    for (const fn of documentListeners.click || []) fn({ type: "click", button: 0, target: link });
    await settle();
    // Appen skifter URL på stedet: samme sti, ny querystreng. Det er ingen ny sidevisning.
    history.replaceState(null, "", "/scan/?utm_source=news&token=ANDET-TOKEN");
    for (const fn of timers.splice(0)) fn();
    await settle();
  } catch (error) {
    return { fejl: error.message, requests: [] };
  }
  return { fejl: null, requests: sent };
}

const parse = (body) => {
  try {
    return JSON.parse(body);
  } catch {
    return {};
  }
};

const result = { src, website: attrs["data-website-id"] || null, domains: attrs["data-domains"] || null, inline: inline.length, scenarier: {} };
for (const [name, hostname] of [["publiceret", "eucomplypro.com"], ["forhaandsvisning", "preview-123.pages.dev"]]) {
  const r = await run({ hostname });
  const payloads = r.requests.map((q) => ({ url: q.url, ...parse(q.body) }));
  const pageviews = payloads.filter((q) => q.type === "event" && !(q.payload && q.payload.name));
  const named = payloads.filter((q) => q.type === "event" && q.payload && q.payload.name);
  result.scenarier[name] = {
    fejl: r.fejl,
    requests: r.requests.length,
    pageviews: pageviews.map((q) => ({
      url: q.payload.url,
      referrer: q.payload.referrer ?? null,
      website: q.payload.website,
      hostname: q.payload.hostname,
    })),
    haendelser: named.map((q) => ({ navn: q.payload.name, data: q.payload.data || null })),
    endepunkter: [...new Set(r.requests.map((q) => q.url))],
    laekker: r.requests.some((q) => /SECRET|ANDET-TOKEN/.test(q.body || "")),
  };
}
process.stdout.write(JSON.stringify(result) + "\n");
