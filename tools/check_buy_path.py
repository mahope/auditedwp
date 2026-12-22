#!/usr/bin/env python3
"""Mål den vej en betalende kunde går, fra salgsside til kvittering, mod LIVE.

De øvrige porte læser repoet. Denne læser det udgivne site og de tjenester, et
køb afhænger af, og er rød når noget låser et køb eller en kvittering:

1. En salgsside svarer ikke 200, eller den mangler sit eget betalingslink:
   `/pro/` og `/pricing/` i fire sprog skal have både års- og lifetime-linket,
   hver skabelonside sit eget (`TEMPLATE_PAGES`), `/store/` pakken.
2. Et betalingslink på siderne svarer ikke 200.
3. En side sælger et produkt med `on_sale: false` i stripe_products.json.
4. `/refund/`, `/terms/` eller `/privacy/` mangler eller nævner ikke sælgeren.
5. Kvitteringssiden svarer ikke. Dér får kunden sin nøgle eller sit download.
6. Licens-API'et svarer andet end 404 på en ukendt nøgle. 5xx låser betalende
   kunder ude.
7. En `<loc>` i sitemapet svarer ikke 200.

Hvad den IKKE kan se: om et betalingslink er **aktivt** i Stripe. Målt
22/12-2026 svarer buy.stripe.com 403 på et link der ikke findes, men siden
hentes med en skal, der først i browseren afgør om linket er deaktiveret. En
grøn port betyder derfor "linket findes", og om det kan betales skal ses i
Stripe eller i en browser.

Netværksfejl er noter, ikke fund, men en kørsel uden en eneste måling i en
kategori er rød: ellers ville en runner uden net se ud som et sundt site.
Forventede undtagelser ligger med begrundelse i `tools/buy_path.json`.

Den kører efter deploy i deploy-site.yml og ikke i PR-gaten, fordi produktion
er det gamle site indtil deployet er ude. Selvtesten bruger et falsk net og
står i gaten.

    python3 tools/check_buy_path.py
    python3 tools/check_buy_path.py --selftest
"""

import json
import os
import re
import sys
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
AGREEMENT = os.path.join(ROOT, "tools", "buy_path.json")
CONTRACT = os.path.join(ROOT, "tools", "stripe_products.json")
SITE = "https://eucomplypro.com"
THANKS = ("https://mahope.tools/thanks", "https://mahope.tools/thanks?session_id=cs_test_gate")
LICENSE_API = "https://mahope.tools/api/license/validate"
TIMEOUT = 20
WORKERS = 8

# Browser-UA. Uden den får nogle Payment Links et andet svar end en
# rigtig køber, og en gate der måler en anden side er ikke en gate.
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")

STRIPE_RE = re.compile(r"https://buy\.stripe\.com/[A-Za-z0-9]+")
LOC_RE = re.compile(r"<loc>([^<]+)</loc>")

PRO_PAGES = tuple(lang + page for lang in ("/", "/da/", "/de/", "/fr/") for page in ("pro/", "pricing/"))
TEMPLATE_PAGES = {
    "/store/": "eucomply-template-bundle",
    "/store/dpa/": "eucomply-dpa",
    "/store/nis2-clauses/": "eucomply-nis2-clauses",
    "/store/nda-clauses/": "eucomply-nda-clauses",
    "/store/eaa-statement/": "eucomply-eaa-statement",
    "/store/report-kit/": "eucomply-report-kit",
    "/nis2-checklist/": "eucomply-nis2-clauses",
    "/eaa-checklist/": "eucomply-eaa-statement",
}
SIBLING_PAGES = ("/deskuptime/", "/transmute/")
LEGAL_PAGES = ("/refund/", "/terms/", "/privacy/")
SELLER = "CVR 39413892"


def fetch(url, method="GET", data=None):
    """Returnér (status, krop, fejl). Netværksfejl skal give en note, ikke en fejl."""
    headers = {"User-Agent": UA}
    body = None
    if data is not None:
        headers["Content-Type"] = "application/json"
        body = json.dumps(data).encode()
    request = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            return response.status, response.read().decode("utf-8", "replace"), None
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "replace"), None
    except Exception as exc:  # noqa: BLE001 - netværk skal give en note, ikke en fejl
        return None, "", str(exc)


def _exceptions(agreement, kind):
    """{url: begrundelse} for en art undtagelse."""
    return {c["url"]: c.get("reason", "ikke begrundet") for c in agreement.get(kind, [])}


def collect(agreement, products, get=fetch):
    """Alle kontroller. Returnér (fund, noter, målte antal pr. kategori)."""
    findings, notes = [], []
    facts = {"salgssider": 0, "betalingslinks": 0, "juridiske sider": 0, "kvittering": 0,
             "licens-API": 0, "sitemap": 0}
    by_key = {p["product_key"]: p for p in products}
    paused = {p["url"]: p["label"] for p in products if p.get("on_sale") is False}

    def many(urls):
        with ThreadPoolExecutor(WORKERS) as pool:
            return list(zip(urls, pool.map(get, urls)))

    def measured(url, answer, fact):
        """Tæl svaret, eller skriv en note når der intet svar var."""
        if answer[2]:
            notes.append("%s kunne ikke hentes: %s" % (url, answer[2]))
            return False
        facts[fact] += 1
        return True

    expected = {SITE + rel: ("eucomply-pro", "eucomply-pro-lifetime") for rel in PRO_PAGES}
    expected.update({SITE + rel: (key,) for rel, key in TEMPLATE_PAGES.items()})
    expected.update({SITE + rel: () for rel in SIBLING_PAGES})
    links = set()
    for url, answer in many(list(expected)):
        if not measured(url, answer, "salgssider"):
            continue
        status, body, _ = answer
        if status != 200:
            findings.append("%s svarer %s — en kunde kan ikke nå købsknappen" % (url, status))
            continue
        found = set(STRIPE_RE.findall(body))
        for key in expected[url]:
            if by_key[key]["url"] not in found:
                findings.append("%s mangler betalingslinket til %s" % (url, by_key[key]["label"]))
        for link in sorted(found & set(paused)):
            findings.append("%s sælger %s, som ikke er i salg" % (url, paused[link]))
        links |= found - set(paused)

    closed = _exceptions(agreement, "closed_checkout")
    for link, answer in many(sorted(links)):
        if not measured(link, answer, "betalingslinks") or answer[0] == 200:
            continue
        if link in closed:
            notes.append("%s svarer %s — registreret undtagelse: %s" % (link, answer[0], closed[link]))
        else:
            findings.append("%s svarer %s — købet kan ikke gennemføres" % (link, answer[0]))

    for url, answer in many([SITE + rel for rel in LEGAL_PAGES]):
        if measured(url, answer, "juridiske sider"):
            if answer[0] != 200:
                findings.append("%s svarer %s — køberen kan ikke læse vilkårene" % (url, answer[0]))
            elif SELLER not in answer[1]:
                findings.append("%s nævner ikke sælgeren (%s)" % (url, SELLER))

    for url, answer in many(list(THANKS)):
        if measured(url, answer, "kvittering") and answer[0] != 200:
            findings.append("kvitteringssiden %s svarer %s — kunden får ingen licensnøgle" % (url, answer[0]))

    answer = get(LICENSE_API, method="POST",
                 data={"license_key": "0" * 32, "device_id": "check-buy-path", "product": "eucomply-pro"})
    if measured(LICENSE_API, answer, "licens-API") and answer[0] != 404:
        findings.append("licens-API svarer %s på en ukendt nøgle, 404 er det rigtige svar%s"
                        % (answer[0], " — betalende kunder låses ude" if answer[0] >= 500 else ""))

    url = SITE + "/sitemap.xml"
    status, body, err = get(url)
    if err:
        notes.append("%s kunne ikke hentes: %s" % (url, err))
    elif status != 200 or not LOC_RE.search(body):
        findings.append("%s svarer %s uden brugbare <loc>" % (url, status))
    else:
        dead = _exceptions(agreement, "dead_in_sitemap")
        for loc, answer in many(sorted(set(LOC_RE.findall(body)))):
            if not measured(loc, answer, "sitemap") or answer[0] == 200:
                continue
            if loc in dead:
                notes.append("%s svarer %s — registreret undtagelse: %s" % (loc, answer[0], dead[loc]))
            else:
                findings.append("%s står i sitemapet, men svarer %s" % (loc, answer[0]))

    findings += ["intet målt i kategorien %s" % name for name, count in facts.items() if not count]
    return findings, notes, facts


def _load(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def _selftest():
    """Et falsk, sundt site er grønt, og hver fejl gør det rødt med rette besked."""
    products = _load(CONTRACT)["products"]
    urls = {p["product_key"]: p["url"] for p in products}
    paused = next(p["url"] for p in products if p.get("on_sale") is False)
    pro, dpa = urls["eucomply-pro"], urls["eucomply-dpa"]

    def site():
        pages = {SITE + rel: (200, pro + '" ' + urls["eucomply-pro-lifetime"]) for rel in PRO_PAGES}
        pages.update({SITE + rel: (200, urls[key]) for rel, key in TEMPLATE_PAGES.items()})
        pages.update({SITE + rel: (200, "") for rel in SIBLING_PAGES})
        pages.update({SITE + rel: (200, SELLER) for rel in LEGAL_PAGES})
        pages.update({url: (200, "") for url in THANKS})
        pages.update({p["url"]: (200, "") for p in products})
        pages[LICENSE_API] = (404, "")
        pages[SITE + "/sitemap.xml"] = (200, "<loc>%s/pro/</loc><loc>%s/guide/</loc>" % (SITE, SITE))
        pages[SITE + "/guide/"] = (200, "")
        return pages

    def measure(changes, agreement):
        pages = dict(site(), **changes)

        def get(url, method="GET", data=None):
            if url not in pages:
                return 404, "", None
            return (None, "", "intet net") if pages[url] is None else pages[url] + (None,)
        return collect(agreement, products, get)

    guide = SITE + "/guide/"
    cases = (
        ("salgsside der er redirectet væk", {SITE + "/pricing/": (404, "")}, "kan ikke nå købsknappen"),
        ("Pro-side uden lifetime-link", {SITE + "/da/pro/": (200, pro)}, "Lifetime"),
        ("skabelonside uden sit eget link", {SITE + "/store/dpa/": (200, pro)}, "mangler betalingslinket"),
        ("side der sælger et pauset produkt", {SITE + "/deskuptime/": (200, paused)}, "ikke er i salg"),
        ("dødt betalingslink", {dpa: (403, "")}, "kan ikke gennemføres"),
        ("manglende refund-politik", {SITE + "/refund/": (404, "")}, "kan ikke læse vilkårene"),
        ("vilkår uden sælger", {SITE + "/terms/": (200, "")}, "nævner ikke sælgeren"),
        ("kvittering der er nede", {THANKS[0]: (500, "")}, "ingen licensnøgle"),
        ("licens-API på 503", {LICENSE_API: (503, "")}, "låses ude"),
        ("licens-API der godkender en ukendt nøgle", {LICENSE_API: (200, "")}, "404 er det rigtige"),
        ("død side i sitemapet", {guide: (404, "")}, "står i sitemapet"),
        ("kategori uden en eneste måling", {url: None for url in THANKS}, "intet målt"),
    )
    ok = True

    def report(name, passed, detail):
        nonlocal ok
        ok = ok and passed
        print("   %s  %s%s" % ("OK  " if passed else "FEJL", name, "" if passed else "  — %s" % detail))

    findings, _, _ = measure({}, {})
    report("et sundt site er grønt", not findings, findings[:2])
    for name, changes, needle in cases:
        findings, _, _ = measure(changes, {})
        report(name + " er rød", any(needle in f for f in findings), findings[:2])
    findings, notes, _ = measure({guide: (404, "")}, {"dead_in_sitemap": [{"url": guide, "reason": "selvtest"}]})
    report("registreret undtagelse er en note", not findings and any(guide in n for n in notes), findings[:2])
    print("SELFTEST %s — %d cases" % ("GRØN" if ok else "RØD", len(cases) + 2))
    return ok


def main(argv):
    if "--selftest" in argv:
        return 0 if _selftest() else 1
    findings, notes, facts = collect(_load(AGREEMENT), _load(CONTRACT)["products"])
    for note in notes:
        print("   NOTE  %s" % note)
    for finding in findings:
        print("   FUND  %s" % finding)
    print("KØBSVEJ-GATE %s — %d fund. Målt: %s"
          % ("RØD" if findings else "GRØN", len(findings), ", ".join("%d %s" % (n, k) for k, n in facts.items())))
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
