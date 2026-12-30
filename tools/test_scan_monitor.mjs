/**
 * node tools/test_scan_monitor.mjs
 *
 * The monitoring box on the four scan pages, run with a stand-in page and
 * server. A visitor whose site is already monitored must still be able to stop
 * the checks from the page. No network.
 */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";

let passed = 0;
const failures = [];
async function test(name, fn) {
  try { await fn(); passed++; } catch (e) { failures.push(`${name}: ${e && e.message}`); }
}

function open(page, replies) {
  const html = readFileSync(new URL(`../site/${page}/index.html`, import.meta.url), "utf8");
  const script = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map((m) => m[1]).find((s) => s.includes("mon-unsub-link"));
  const byId = new Map(), sent = [], store = new Map();
  const element = () => {
    const on = {};
    return {
      on, value: "", textContent: "", innerHTML: "", className: "", hidden: false, disabled: false, style: {},
      addEventListener: (type, fn) => { on[type] = fn; }, appendChild() {}, removeChild() {}, scrollIntoView() {}, focus() {}, select() {}, requestSubmit() {},
    };
  };
  const get = (id) => byId.get(id) || byId.set(id, element()).get(id);
  get("mon-unsub").hidden = true;
  vm.runInNewContext(script, {
    document: { getElementById: get, querySelectorAll: () => [], createElement: element, body: element() },
    location: { search: "", origin: "https://eucomplypro.com", pathname: "/scan/" },
    localStorage: { getItem: (k) => store.get(k) || null, setItem: (k, v) => store.set(k, v), removeItem: (k) => store.delete(k) },
    history: { replaceState() {} }, navigator: {}, window: {}, setTimeout, URL, URLSearchParams,
    fetch: async (url, init) => {
      sent.push({ path: new URL(url).pathname, body: JSON.parse(init.body) });
      const [status, body] = replies[sent.length - 1];
      return { ok: status < 300, status, json: async () => body };
    },
  });
  const event = { preventDefault() {} };
  get("url-input").value = "site.example";
  get("mon-email").value = "owner@shop.example";
  return { get, sent, register: () => get("mon-form").on.submit(event), stop: () => get("mon-unsub-link").on.click(event) };
}

const MONITORED = {
  "scan": 'This site is already monitored. If you registered it, enter the same email address and click stop below.',
  "da/scan": 'Sitet overvåges allerede. Har du selv tilmeldt det, så skriv samme e-mailadresse og klik på stop herunder.',
  "de/scan": 'Diese Website wird bereits überwacht. Haben Sie sie selbst registriert, geben Sie dieselbe E-Mail-Adresse ein und klicken Sie unten auf Stoppen.',
  "fr/scan": 'Ce site est déjà surveillé. Si vous l’avez enregistré vous-même, saisissez la même adresse e-mail et cliquez ci-dessous pour arrêter.',
};

for (const page of Object.keys(MONITORED)) {
  await test(`${page}: the page promises no email while alerts are off`, () => {
    const html = readFileSync(new URL(`../site/${page}/index.html`, import.meta.url), "utf8");
    assert.ok(!/you get an email|du får en e-mail|Sie erhalten eine E-Mail|vous recevrez un e-mail/.test(html), "an email is still promised");
  });
  await test(`${page}: an already monitored site can be stopped from the page`, async () => {
    const p = open(page, [[409, { error: "already monitored", ownerTokenRequired: true }], [200, { ok: true, message: "stopped" }]]);
    await p.register();
    assert.equal(p.get("mon-unsub").hidden, false, "the stop link stays hidden");
    assert.equal(p.get("mon-msg").textContent, MONITORED[page], "the visitor is sent looking for a code");
    await p.stop();
    assert.deepEqual(p.sent[1], { path: "/unregister", body: { url: "site.example", email: "owner@shop.example" } });
    assert.equal(p.get("mon-msg").textContent, "stopped");
  });
  await test(`${page}: another refusal shows no stop link`, async () => {
    const p = open(page, [[503, { error: "full" }]]);
    await p.register();
    assert.equal(p.get("mon-unsub").hidden, true);
  });
}

for (const f of failures) console.log("FEJL", f);
console.log(`${passed} passed, ${failures.length} failed`);
process.exit(failures.length ? 1 : 0);
