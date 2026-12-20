#!/usr/bin/env python3
"""Gat: en besøgende skal tælles, og querystrengen må ikke følge med.

Baggrund
--------
Besøgsstatistikken for eucomplypro.com kører på selvhostet Umami
(stats.mahoje.dk, skiftet fra det tidligere værktøj 20/12-2026). Før skiftet
viste det **0 besøgende, 0 sidevisninger, 0 s** i 28 dage, mens Cloudflare
viste 5265 unikke besøgende-dage, som tæller bots. De to tal kunne ikke løse
striden fra hinanden, og det er præcis derfor denne gate findes. "0 besøgende"
kan betyde ingen trafik **eller** en tag, der sender intet, og intet i repoet
skilte de to.

Umami har to nye fejlformer, som det tidligere værktøj ikke havde:

- Umami gemmer hele querystrengen, hvor det tidligere værktøj kun beholdt stien. Et token,
  et id eller en e-mail i en URL havner ellers i statistikdatabasen. Siden
  skal derfor definere `umamiBeforeSend` før trackeren.
- Umami sender en sidevisning for hvert `replaceState`, så en side der
  opdaterer sin URL på stedet tæller flere gange.

Denne port gør forskellen til en egenskab ved filerne:

1. **Dækning.** Hver publiceret side med et `<head>` skal køre hele sættet:
   scrubberen (`umamiBeforeSend`, inline), derefter trackeren med
   `data-before-send="umamiBeforeSend"`, derefter hændelsesfilen. En side uden
   tag tæller intet, og en side uden scrubber tæller for meget.
2. **CSP må ikke blokere.** Uden `script-src` dør scriptet; uden `connect-src`
   dør *eventet*, stille; uden `'unsafe-inline'` dør scrubberen, og trackeren
   sender querystrengen som den er. Alle tre ser ens ud i koden.
3. **Ét website-id.** Træet, byggeren og den optagede tracker skal være enige,
   så et roteret id ikke efterlader porten med en gammel fixture.
4. **Adfærd.** Den publicerede side køres med den rigtige, optagede tracker i
   en stubbet DOM (`tools/analytics_probe.mjs`): præcis ét pageview med rigtigt
   website-id og domæne, ingen querystreng undtagen utm_* og ref, intet token i
   nogen request, ingen ekstra sidevisning ved `replaceState`, ét udgående
   link-event, og ingen request fra en forhåndsvisningsvært.

Kontrol 1-3 er deterministiske. Kontrol 4 kræver `node` (repoet kræver
Node >= 22); mangler den, er porten **rød** med beskeden, fordi en port
der springer over sin egen kontrol er grøn uden at have kontrolleret
noget — samme fejlklasse som opgave 9's kanin-hul.

Kørsel
------
    python3.13 tools/check_analytics.py             # gaten
    python3.13 tools/check_analytics.py --selftest   # negative cases
"""

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOLS = os.path.join(ROOT, "tools")
TREE = os.path.join(ROOT, "site-dist")
HEADERS = os.path.join(ROOT, "site", "_headers")
PROBE = os.path.join(TOOLS, "analytics_probe.mjs")
FIXTURE_JS = os.path.join(TOOLS, "fixtures", "umami-tracker.js")
FIXTURE_META = os.path.join(TOOLS, "fixtures", "umami-tracker.json")
EVENTS_SOURCE = os.path.join(ROOT, "site", "assets", "site-events.js")

# Fragmenter har intet <head> — de er inkluderede, ikke udgivne sider.
FRAGMENT_DIRS = ("_partials", "shared")

EXPECTED_EVENT = "Outbound Link: Click"


def any_tracker_tags(builder, text):
    """Alle `<script … src=s.js …>`-tags, uanset hvilket website-id de har."""
    pattern = r"<script\b[^>]*\bsrc=[\"']" + re.escape(builder.UMAMI_SRC) + r"[\"'][^>]*>"
    return [m.group(0) for m in re.finditer(pattern, text, re.I)]


def read(path):
    with open(path, encoding="utf-8", errors="surrogateescape") as fh:
        return fh.read()


def _builder():
    """Byggerens egne konstanter, så baseline er præcis hvad han indsætter."""
    sys.path.insert(0, TOOLS)
    import build_public_tree

    return build_public_tree


def _sources(directive_text):
    """Kilder uden skema, så 'https://x' og 'x' kan sammenlignes."""
    for source in directive_text.split():
        yield re.sub(r"^https?://", "", source)


def csp_directives(tree=None):
    """Alle CSP-direktiver som navn -> sæt af kilder.

    Læses fra det **publicerede** træs egen `_headers`, fordi det er den
    CSP der gælder for de udgivne sider. Kildefilen bruges kun som
    reserve, hvis træet ikke har sin egen.
    """
    path = os.path.join(tree, "_headers") if tree else HEADERS
    if not os.path.isfile(path):
        path = HEADERS
    directives = {}
    for line in read(path).splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        _, _, value = line.partition(":")
        for part in value.split(";"):
            name, _, sources = part.strip().partition(" ")
            if not name:
                continue
            directives.setdefault(name.lower(), set()).update(_sources(sources))
    return directives


def probe(page_path, events_path):
    """Kør den publicerede side med den optagede tracker. Returnerer (resultat, fejltekst)."""
    if not shutil.which("node"):
        return None, "node ikke fundet — adfærdskontrollen kan ikke køres"
    proc = subprocess.run(
        ["node", PROBE, page_path, FIXTURE_JS, events_path],
        capture_output=True, text=True, timeout=120,
    )
    if proc.returncode != 0:
        return None, (proc.stderr or proc.stdout).strip()[:300] or f"probe exit {proc.returncode}"
    try:
        return json.loads(proc.stdout.strip().splitlines()[-1]), None
    except (ValueError, IndexError):
        return None, f"probe-output kunne ikke læses: {proc.stdout[:200]!r}"


def _diagnose_untagged(builder, text):
    """Hvad mangler på en side med <head>, der ikke kører hele sættet."""
    loader = builder.LOADER_RE.search(text)
    if not loader:
        foreign = [
            site_id
            for tag in any_tracker_tags(builder, text)
            for site_id in re.findall(r'data-website-id="([^"]+)"', tag)
        ]
        if foreign:
            return (
                f"har en tracker med et andet website-id ({foreign[0]}) end det byggeren sætter ind "
                f"({builder.UMAMI_WEBSITE_ID}) — besøgene havner på et andet site"
            )
        if builder.UMAMI_SRC in text:
            return (
                "nævner kun scriptet i tekst, uden at have taggen — "
                "besøg på siden tælles ikke, selv om URL'en står i siden"
            )
        return "mangler analytics-tag — besøg på siden tælles ikke"
    problems = []
    scrub = builder.SCRUB_RE.search(text)
    opening = text[loader.start():text.find(">", loader.start())]
    if not scrub:
        problems.append(
            "har trackeren uden umamiBeforeSend-scrubberen — querystrengen "
            "(tokens, id'er) ville blive gemt i Umami"
        )
    elif scrub.start() > loader.start():
        problems.append("har scrubberen efter trackeren — den skal defineres foran s.js")
    if not builder.BEFORE_SEND_ATTR_RE.search(opening):
        problems.append('mangler data-before-send="umamiBeforeSend" på trackeren')
    if not builder.EVENTS_RE.search(text):
        problems.append(f"mangler hændelsesfilen {builder.UMAMI_EVENTS_SRC}")
    return "; ".join(problems) or "kører ikke hele sættet"


def collect(tree=TREE):
    """Fund + fakta for det publicerede træ."""
    findings, facts = [], {}
    builder = _builder()
    facts["script_src"] = builder.UMAMI_SRC
    facts["website_id"] = builder.UMAMI_WEBSITE_ID

    if not os.path.isdir(tree):
        findings.append(f"publiceret træ findes ikke: {tree} (kør build_public_tree.py først)")
        return findings, facts

    pages = sorted(
        os.path.join(root, name)
        for root, _, names in os.walk(tree)
        for name in names
        if name.endswith(".html")
    )
    tagged, untagged, fragments = [], [], []
    for page in pages:
        relative = os.path.relpath(page, tree)
        text = read(page)
        if builder.has_analytics(text):
            tagged.append(relative)
            continue
        if "</head>" not in text.lower():
            # Intet <head>: kun gyldigt for inkluderede fragmenter.
            fragments.append(relative)
            if not relative.split(os.sep)[0] in FRAGMENT_DIRS:
                findings.append(
                    f"{relative} har hverken analytics-tag eller <head> — "
                    "en publiceret side uden <head> er en fil, intet renderer"
                )
            continue
        untagged.append(relative)
    for relative in untagged:
        findings.append(f"{relative} {_diagnose_untagged(builder, read(os.path.join(tree, relative)))}")
    facts.update(pages=len(pages), tagget=len(tagged), fragmenter=len(fragments))

    if not tagged:
        findings.append("ingen publiceret side har taggen — mærkets 0 besøgende kan ikke læses som trafik")

    # Ét website-id og ét domæne i hele træet.
    ids, domains = set(), set()
    for relative in tagged:
        text = read(os.path.join(tree, relative))
        trackers = any_tracker_tags(builder, text)
        if len(trackers) != 1:
            findings.append(f"{relative} har {len(trackers)} tracker-tags (skal være præcis 1) — besøg tælles dobbelt")
        for opening in trackers:
            ids.update(re.findall(r'data-website-id="([^"]+)"', opening))
            domains.update(re.findall(r'data-domains="([^"]*)"', opening))
    facts["website_ids"] = sorted(ids)
    for website_id in sorted(ids - {builder.UMAMI_WEBSITE_ID}):
        findings.append(f"website-id {website_id} i træet er ikke det byggeren sætter ind ({builder.UMAMI_WEBSITE_ID})")
    for domain in sorted(domains - {builder.UMAMI_DOMAIN}):
        findings.append(f"data-domains er {domain!r}, byggeren sætter {builder.UMAMI_DOMAIN!r} — besøg tælles ikke")

    # CSP må ikke blokere hverken scriptet, eventet eller scrubberen.
    csp = csp_directives(tree)
    origin = re.sub(r"^(https?://)?([^/]+).*$", r"\2", builder.UMAMI_SRC)
    for directive, needed, why in (
        ("script-src", origin, "scriptet bliver blokeret, taggen dør"),
        ("connect-src", origin, "scriptet loades, men eventet bliver blokeret — taggen dør stille"),
        (
            "script-src", "'unsafe-inline'",
            "det indlejrede umamiBeforeSend-script bliver blokeret, og trackeren sender querystrengen som den er",
        ),
        ("script-src", "'self'", "hændelsesfilen bliver blokeret"),
    ):
        if needed not in csp.get(directive, set()):
            findings.append(f"Content-Security-Policy mangler {needed} i {directive}: {why}")

    # Hændelsesfilen skal ligge i træet, og være den vi har i kilden.
    events_in_tree = os.path.join(tree, builder.UMAMI_EVENTS_SRC.lstrip("/"))
    if tagged:
        if not os.path.isfile(events_in_tree):
            findings.append(f"{builder.UMAMI_EVENTS_SRC} findes ikke i det publicerede træ — siderne peger på en 404")
        elif read(events_in_tree) != read(EVENTS_SOURCE):
            findings.append(f"{builder.UMAMI_EVENTS_SRC} i træet er ikke site/assets/site-events.js — træet er forældet")

    # Fixture og bygger skal være enige om trackeren.
    if not os.path.isfile(FIXTURE_META):
        findings.append(f"fixture-metadata mangler: {FIXTURE_META}")
    elif not os.path.isfile(FIXTURE_JS):
        findings.append(f"optaget tracker mangler: {FIXTURE_JS}")
    else:
        meta = json.loads(read(FIXTURE_META))
        with open(FIXTURE_JS, "rb") as fh:
            actual = hashlib.sha256(fh.read()).hexdigest()
        if meta.get("sha256") != actual:
            findings.append(
                "den optagede tracker er ændret efter optagelsen (sha256 afviger fra "
                f"{os.path.basename(FIXTURE_META)}) — genhent den uændret fra {meta.get('source_url')}, "
                "ellers måles der på en proxy"
            )
        if meta.get("source_url") != builder.UMAMI_SRC:
            findings.append(
                f"optaget tracker kommer fra {meta.get('source_url')}, byggeren indsætter {builder.UMAMI_SRC}"
            )

    # Adfærd: den publicerede side, kørt med den rigtige tracker.
    if tagged and os.path.isfile(events_in_tree) and os.path.isfile(FIXTURE_JS):
        page = os.path.join(tree, tagged[0])
        result, error = probe(page, events_in_tree)
        if error:
            findings.append(f"adfærdskontrol kunne ikke køres på {tagged[0]}: {error}")
        else:
            findings.extend(_behaviour_findings(builder, result))
    return findings, facts


def _behaviour_findings(builder, result):
    findings = []
    scenarios = result.get("scenarier", {})
    live = scenarios.get("publiceret", {})
    preview = scenarios.get("forhaandsvisning", {})
    if live.get("fejl"):
        findings.append(f"analytics-taggen kaster på produktionsværten: {live['fejl']}")
        return findings
    views = live.get("pageviews", [])
    if len(views) != 1:
        findings.append(
            f"analytics-taggen sender {len(views)} pageviews (skal være præcis 1, også efter et "
            "replaceState på samme sti) — taggen er til stede, men tallet er forkert"
        )
    for view in views[:1]:
        if view.get("website") != builder.UMAMI_WEBSITE_ID:
            findings.append(f"pageview rapporteres til website {view.get('website')}, ikke {builder.UMAMI_WEBSITE_ID}")
        if view.get("hostname") != builder.UMAMI_DOMAIN:
            findings.append(f"pageview rapporteres til {view.get('hostname')} i stedet for {builder.UMAMI_DOMAIN}")
        if view.get("url") != "/scan/?utm_source=news":
            findings.append(
                f"pageview sendes med url {view.get('url')!r}, skal være '/scan/?utm_source=news' "
                "— querystrengen er ikke skåret ned til utm_* og ref"
            )
        if view.get("referrer") != "https://example.org/a/b":
            findings.append(f"referreren sendes som {view.get('referrer')!r}, skal være 'https://example.org/a/b'")
    if live.get("laekker"):
        findings.append("en request indeholder indholdet af en querystreng (token) — umamiBeforeSend renser ikke")
    if not any(url.endswith("/api/c") for url in live.get("endepunkter", [])):
        findings.append("pageview sendes ikke til analytics-endpointet /api/c")
    names = [event.get("navn") for event in live.get("haendelser", [])]
    if names != [EXPECTED_EVENT]:
        findings.append(
            f"et klik på et udgående link sender hændelserne {names}, skal være ['{EXPECTED_EVENT}'] "
            "— hændelsesfilen virker ikke sammen med trackeren"
        )
    if preview.get("requests"):
        findings.append(
            f"en forhåndsvisningsvært sender {preview['requests']} requests — data-domains holder den ikke ude af tallene"
        )
    return findings


def make_tree(tmp, pages=("index.html", "scan/index.html"), tag=True, csp=None):
    """Byg et minimalt publiceret træ til selftesten.

    Taggen er byggerens **egne** `UMAMI_TAG`, ikke en håndskrevet
    erstatning: en baseline der kun har `<script src>` uden scrubberen
    ville være rød i portens egen adfærdskontrol, og så ville alle
    mutationer se røde ud af en fejl i baseline.
    """
    builder = _builder()
    body = "<html><head><title>t</title>%s</head><body>side</body></html>"
    for page in pages:
        path = os.path.join(tmp, page)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(body % (builder.UMAMI_TAG if tag else ""))
    if csp is None:
        origin = re.sub(r"^(https?://)?([^/]+).*$", r"\2", builder.UMAMI_SRC)
        csp = (
            "/*\n  Content-Security-Policy: default-src 'self'; "
            f"script-src 'self' 'unsafe-inline' https://{origin}; connect-src 'self' https://{origin}\n"
        )
    with open(os.path.join(tmp, "_headers"), "w", encoding="utf-8") as fh:
        fh.write(csp)
    events = os.path.join(tmp, builder.UMAMI_EVENTS_SRC.lstrip("/"))
    os.makedirs(os.path.dirname(events), exist_ok=True)
    shutil.copyfile(EVENTS_SOURCE, events)
    return tmp


def _expect_red(name, mutate, mention, extra):
    """Kør en mutation og kræv at porten bliver rød med den omtalte tekst.

    Returnerer sandhed. Kalderen summerer selv — en lokal `ok = False` er
    præcis den fejl, der gjorde seks selftest-cases grønne i
    check_asset_delivery.py (iteration 84).
    """
    tmp = tempfile.mkdtemp(prefix="analytics-")
    try:
        tree = make_tree(tmp)
        mutate(tree)
        findings, _ = collect(tree=tree)
        if not findings:
            print(f"  FEJL: {name} gav en grøn port — mutationen testede intet")
            return False
        if not any(mention in f for f in findings):
            print(f"  FEJL: {name} blev rød, men uden '{mention}': {findings[0]}")
            return False
        extra[0] += 1
        return True
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _edit_page(tree, relative, transform):
    page = os.path.join(tree, relative)
    text = read(page)
    changed = transform(text)
    if changed == text:
        raise AssertionError(f"mutationen ændrede intet i {relative}")
    with open(page, "w", encoding="utf-8") as fh:
        fh.write(changed)


def _selftest():
    ok = True
    extra = [0]
    builder = _builder()

    # Baseline først, så mutationerne ikke kan være grønne af en fejl i porten.
    tmp = tempfile.mkdtemp(prefix="analytics-")
    try:
        findings, facts = collect(tree=make_tree(tmp))
        if findings:
            print(f"  FEJL: grønt baseline-træ er rødt: {findings[0]}")
            ok = False
        elif facts.get("tagget") != 2:
            print(f"  FEJL: baseline læste {facts.get('tagget')} sider med tag (forventede 2)")
            ok = False
        else:
            print("  grønt baseline-træ: 2 sider, hele sættet på begge, ét pageview uden querystreng")
            extra[0] += 1
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    def drop_tag(tree):
        with open(os.path.join(tree, "scan", "index.html"), "w", encoding="utf-8") as fh:
            fh.write("<html><head><title>t</title></head><body>side</body></html>")

    def write_headers(text):
        def mutate(tree):
            with open(os.path.join(tree, "_headers"), "w", encoding="utf-8") as fh:
                fh.write(text)
        return mutate

    origin = "https://stats.mahoje.dk"
    drop_connect_src = write_headers(
        f"/*\n  Content-Security-Policy: script-src 'self' 'unsafe-inline' {origin}\n")
    drop_script_src = write_headers(
        f"/*\n  Content-Security-Policy: connect-src 'self' {origin}\n")
    drop_unsafe_inline = write_headers(
        f"/*\n  Content-Security-Policy: script-src 'self' {origin}; connect-src 'self' {origin}\n")

    foreign_id = "00000000-0000-0000-0000-000000000000"

    def foreign_website_id(tree):
        _edit_page(tree, "index.html", lambda t: t.replace(builder.UMAMI_WEBSITE_ID, foreign_id))

    def extra_foreign_tracker(tree):
        # Bevarer hele det rigtige sæt, så fundet er om det **fremmede** id.
        extra_tag = builder.UMAMI_LOADER.replace(builder.UMAMI_WEBSITE_ID, foreign_id)
        _edit_page(tree, "index.html", lambda t: t.replace("</head>", extra_tag + "</head>"))

    def wrong_domain(tree):
        _edit_page(tree, "index.html", lambda t: t.replace(f'data-domains="{builder.UMAMI_DOMAIN}"', 'data-domains="andet.dk"'))

    def page_without_head(tree):
        path = os.path.join(tree, "blog", "post", "index.html")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("<div>fragment der slap igennem uden head</div>")

    def tracker_without_scrubber(tree):
        _edit_page(tree, "index.html", lambda t: t.replace(builder.UMAMI_SCRUB, ""))

    def tracker_without_attribute(tree):
        _edit_page(tree, "index.html", lambda t: t.replace(' data-before-send="umamiBeforeSend"', ""))

    def scrubber_after_tracker(tree):
        _edit_page(tree, "index.html",
                   lambda t: t.replace(builder.UMAMI_SCRUB + builder.UMAMI_LOADER, builder.UMAMI_LOADER + builder.UMAMI_SCRUB))

    def events_file_missing_from_page(tree):
        _edit_page(tree, "index.html", lambda t: t.replace(builder.UMAMI_EVENTS, ""))

    def events_file_missing_from_tree(tree):
        os.remove(os.path.join(tree, builder.UMAMI_EVENTS_SRC.lstrip("/")))

    def url_mentioned_without_tag(tree):
        # En artikel der nævner scriptet i prosa. Den må ikke tælles som tagget,
        # og byggeren må ikke springe den, fordi URL'en er der.
        path = os.path.join(tree, "blog", "analytics", "index.html")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(
                "<html><head><title>Analytics</title>"
                f"<!-- config: {builder.UMAMI_SRC} --></head>"
                f"<body><p>Sæt src={builder.UMAMI_SRC} i head.</p></body></html>"
            )

    def empty_tree(tree):
        for name in os.listdir(tree):
            if name != "_headers":
                path = os.path.join(tree, name)
                shutil.rmtree(path, ignore_errors=True) if os.path.isdir(path) else os.remove(path)

    def scrubber_keeps_the_query(tree):
        # Scrubberen er til stede og står på rette sted, men skærer intet væk.
        _edit_page(tree, "index.html",
                   lambda t: t.replace("payload.url = u.pathname + (q ? '?' + q : '');", "payload.url = u.pathname + u.search;"))

    def scrubber_counts_replace_state(tree):
        _edit_page(tree, "index.html",
                   lambda t: t.replace("if (!payload.name) { if (payload.url === last) return false; last = payload.url; }", ""))

    def scrubber_keeps_the_referrer_query(tree):
        _edit_page(tree, "index.html", lambda t: t.replace("r.origin + r.pathname", "r.origin + r.pathname + r.search"))

    cases = [
        ("side uden tag", drop_tag, "mangler analytics-tag"),
        ("tracker uden scrubber", tracker_without_scrubber, "umamiBeforeSend-scrubberen"),
        ("tracker uden data-before-send", tracker_without_attribute, "data-before-send"),
        ("scrubber efter tracker", scrubber_after_tracker, "defineres foran s.js"),
        ("hændelsesfil mangler på siden", events_file_missing_from_page, "mangler hændelsesfilen"),
        ("hændelsesfil mangler i træet", events_file_missing_from_tree, "findes ikke i det publicerede træ"),
        ("URL nævnt uden tag", url_mentioned_without_tag, "nævner kun scriptet i tekst"),
        ("CSP uden connect-src", drop_connect_src, "connect-src"),
        ("CSP uden script-src", drop_script_src, "script-src"),
        ("CSP uden 'unsafe-inline'", drop_unsafe_inline, "'unsafe-inline'"),
        ("andet website-id i stedet for det rigtige", foreign_website_id, "andet website-id"),
        ("ekstra tracker med fremmed website-id", extra_foreign_tracker, "ikke det byggeren sætter ind"),
        ("forkert data-domains", wrong_domain, "data-domains"),
        ("publiceret side uden <head>", page_without_head, "hverken analytics-tag eller <head>"),
        ("træ uden sider", empty_tree, "ingen publiceret side har taggen"),
        # Adfærd: mutationer som statikken ikke kan se, men proben kan.
        ("scrubber der beholder querystrengen", scrubber_keeps_the_query, "querystrengen er ikke skåret"),
        ("scrubber der tæller replaceState", scrubber_counts_replace_state, "sender 2 pageviews"),
        ("scrubber der beholder referrerens query", scrubber_keeps_the_referrer_query, "referreren sendes som"),
    ]
    for name, mutate, mention in cases:
        if not _expect_red(name, mutate, mention, extra):
            ok = False

    # Den optagede tracker er ændret: porten skal se det.
    global FIXTURE_JS
    real = FIXTURE_JS
    tmp = tempfile.mkdtemp(prefix="analytics-")
    try:
        altered = os.path.join(tmp, "umami-tracker.js")
        with open(real, "rb") as fh:
            data = fh.read()
        with open(altered, "wb") as fh:
            fh.write(data + "\n/* ændret */".encode("utf-8"))
        FIXTURE_JS = altered
        tree = make_tree(os.path.join(tmp, "tree"))
        findings, _ = collect(tree=tree)
        if not any("er ændret efter optagelsen" in f for f in findings):
            print(f"  FEJL: en ændret tracker-fixture gav ikke fund: {findings[0] if findings else '(grøn)'}")
            ok = False
        else:
            extra[0] += 1
    finally:
        FIXTURE_JS = real
        shutil.rmtree(tmp, ignore_errors=True)

    # Byggerens egen kontrakt.
    if not _builder_injects_on_every_page(extra):
        ok = False

    # Bevis på at selftesten kan fejle: en mutation der umuligt kan finde
    # noget skal give False, ellers er "grøn" her meningsløs.
    if _probe_never_fails():
        print("  FEJL: selftesten kan ikke fejle — mutationen returnerede True")
        ok = False
    else:
        print("  selftesten kan fejle: mutation uden fund returnerer False")
        extra[0] += 1

    if ok:
        print("SELFTEST GRØN — alle %d negative cases fanges" % extra[0])
    return ok


def _builder_injects_on_every_page(extra):
    """Byggeren skal sætte hele sættet ind på enhver side med <head>, i rækkefølge.

    Porten måler det *publicerede* træ, og ingen rigtig side nævner scriptet i
    prosa eller har en halv tag. Uden denne kontrol kunne byggerens egen
    idempotens-test blødes op (tilbage til "URL'en er i siden, så spring")
    uden at nogen port blev rød.

    Kontraktet her er derfor på **byggerens egen funktion**, kørt på de sider
    der netop får den forkerte adfærd. Det er den egenskab, der skal låses, ikke
    et tilfælde af det publicerede træ.
    """
    builder = _builder()
    src = builder.UMAMI_SRC
    no_attribute = builder.UMAMI_LOADER.replace(' data-before-send="umamiBeforeSend"', "")
    cases = [
        (
            "URL nævnt i prosa",
            f"<html><head><!-- config: {src} --></head><body>artikel</body></html>",
        ),
        (
            "tracker uden scrubber",
            f'<html><head>{builder.UMAMI_LOADER}</head><body>s</body></html>',
        ),
        (
            "scrubber efter tracker",
            f"<html><head>{builder.UMAMI_LOADER}{builder.UMAMI_SCRUB}{builder.UMAMI_EVENTS}</head><body>s</body></html>",
        ),
        (
            "tracker uden data-before-send",
            f"<html><head>{builder.UMAMI_SCRUB}{no_attribute}{builder.UMAMI_EVENTS}</head><body>s</body></html>",
        ),
        ("helt uden tag", "<html><head><title>t</title></head><body>s</body></html>"),
    ]
    ok = True
    for name, page in cases:
        result = builder.with_analytics(page)
        if not builder.has_analytics(result):
            print(f"  FEJL: byggeren giver ikke hele sættet i rækkefølge på en side med {name}")
            ok = False
        elif builder.with_analytics(result) != result:
            print(f"  FEJL: byggeren er ikke idempotent på en side med {name}")
            ok = False
        elif len(any_tracker_tags(builder, result)) != 1 or len(builder.EVENTS_RE.findall(result)) != 1:
            print(f"  FEJL: byggeren duplikerer tags på en side med {name}")
            ok = False
    if ok:
        print("  byggeren: hele sættet i rækkefølge på prosa-nævnt, halve og tomme sider; idempotent på alle")
        extra[0] += 1
    return ok


def _probe_never_fails():
    """Selftestens egen modsætning: en mutation der intet kan finde.

    Mutationen skriver det, der allerede står i filen, så den skaber ingen
    forskel. En port hvis selftest sådan kan være grøn, beviser ingenting.
    """
    tmp = tempfile.mkdtemp(prefix="analytics-")
    try:
        findings, _ = collect(tree=make_tree(tmp))  # mutationen: ingen
        return bool(findings)                       # skal være False
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main(argv):
    if "--selftest" in argv:
        return 0 if _selftest() else 1
    findings, facts = collect()
    if findings:
        print(f"ANALYTICS-GATE RØD — {len(findings)} fund:")
        for finding in findings[:20]:
            print(f"  - {finding}")
        if len(findings) > 20:
            print(f"  … og {len(findings) - 20} mere")
        return 1
    print(
        "ANALYTICS-GATE GRØN — {pages} sider, {tagget} med tag, {fragmenter} fragmenter uden <head>, "
        "script-src + connect-src + inline tillader analytics, ét pageview uden querystreng "
        "({website_id})".format(**facts)
    )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
