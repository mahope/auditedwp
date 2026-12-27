#!/usr/bin/env python3
"""Scan site/ (or live URLs) for SEO basics and report what is missing.

    python tools/seo_check.py                 # every page under site/
    python tools/seo_check.py --url https://eucomplypro.com/ https://eucomplypro.com/da/
    python tools/seo_check.py --verbose       # list every finding, not just the summary
    python tools/seo_check.py --selftest      # prove that the checks below can fail

Besides the presence checks it fails on three things that look fine to a presence check:
a description cut mid-sentence, two pages with the same title, and JSON-LD that does not
parse, lacks its required parts or carries a cut description.

Exit code is the number of pages with findings (capped at 125).
"""
import html as htmlmod
import json
import re
import sys
import urllib.request
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SITE = ROOT / "site"
ORIGIN = "https://eucomplypro.com"
SKIP = {"shared/live-check-widget.html", "404.html"}
GENERATORS = ("impressum-generator", "privacy-policy-generator", "terms-of-service-generator",
              "refund-policy-generator", "cookie-policy-generator", "tools")
VERBOSE = "--verbose" in sys.argv


def meta(head, attr, name):
    m = re.search(r'<meta\s+[^>]*%s="%s"[^>]*content="([^"]*)"' % (attr, re.escape(name)), head, re.I)
    return htmlmod.unescape(m.group(1)) if m else None


# Words no finished sentence ends on, in the four languages of the site. "it" and "in" are
# left out: "how to fix it." and "logging out and in." are complete.
DANGLING = set("""
    a an the and or but nor to of on for with without from by at into as than that which who whose
    your our their its how what why when where because is are was were be
    og eller til på af med uden for der som en et den det fra ved hvor hvordan
    und oder mit ohne für auf von zu im am der die das den dem ein eine einen ihr ihre ob wie
    et ou aux au les la le des du de sur pour avec sans dans une un que qui
""".split())
ABBREVIATION = re.compile(r"\b(?:Art|Arts|No|Nr|vs|e\.g|i\.e|z\.B|bzw|inkl)\.$")
SENTENCE_END = ".!?"
CLOSERS = ")]\"'”’»"


def cut_off(desc: str, longer: list | None = None) -> str | None:
    """Why `desc` reads as cut mid-sentence, or None. `longer`: other summaries on the page."""
    d = re.sub(r"\s+", " ", desc).strip()
    if d.endswith(("…", "...")):
        return "ends in an ellipsis"
    if ABBREVIATION.search(d):
        return "ends in an abbreviation"
    stem = d.rstrip(SENTENCE_END)
    last = re.split(r"[\s'’]", stem)[-1].lower()
    if last in DANGLING:
        return f'ends in "{last}"'
    for other in longer or []:
        o = re.sub(r"\s+", " ", other).strip()
        if o.startswith(stem) and o[len(stem):len(stem) + 1] not in ("", *SENTENCE_END):
            return "is the start of a longer summary"
    if not d.rstrip(CLOSERS).endswith(tuple(SENTENCE_END)):
        return "has no closing punctuation"
    return None


def ld_nodes(value) -> list:
    if isinstance(value, list):
        return [n for v in value for n in ld_nodes(v)]
    if isinstance(value, dict):
        return [value] + [n for v in value.values() for n in ld_nodes(v)]
    return []


def check_json_ld(html: str, summaries: list | None = None) -> list:
    """`summaries`: the page's own descriptions, to recognise a cut copy of one of them."""
    f = []
    for raw in re.findall(r"""<script[^>]*type=["']?application/ld\+json["']?[^>]*>(.*?)</script>""", html, re.S | re.I):
        try:
            data = json.loads(raw)
        except ValueError as e:
            f.append(f"JSON-LD does not parse: {e}")
            continue
        for top in data if isinstance(data, list) else [data]:
            if not isinstance(top, dict) or "schema.org" not in str(top.get("@context", "")):
                f.append("JSON-LD without schema.org @context")
            elif "@type" not in top and "@graph" not in top:
                f.append("JSON-LD without @type")
        for node in ld_nodes(data):
            kind = node.get("@type")
            if isinstance(node.get("description"), str):
                why = cut_off(node["description"], summaries)
                if why:
                    f.append(f"JSON-LD description cut off: {why}")
            if kind == "FAQPage" and not node.get("mainEntity"):
                f.append("FAQPage without questions")
            elif kind == "Question":
                answer = node.get("acceptedAnswer")
                if not node.get("name") or not isinstance(answer, dict) or not answer.get("text"):
                    f.append("Question without name or answer")
            elif kind == "ItemList":
                items = node.get("itemListElement") or []
                if not items or [i.get("position") for i in items] != list(range(1, len(items) + 1)):
                    f.append("ItemList without items numbered from 1")
    return f


def title_of(html: str) -> str:
    t = re.search(r"<title>(.*?)</title>", html, re.S)
    return re.sub(r"\s+", " ", htmlmod.unescape(t.group(1))).strip() if t else ""


def duplicate_titles(pages: dict) -> dict:
    """{url: [other urls with the same title]}. Pages kept out of the index do not compete."""
    by_title = {}
    for u, h in pages.items():
        if title_of(h) and not re.search(r'name="robots"[^>]*noindex', h[: h.find("</head>")]):
            by_title.setdefault(title_of(h).casefold(), []).append(u)
    return {u: [o for o in urls if o != u] for urls in by_title.values() if len(urls) > 1 for u in urls}


def _head_ok(target: str) -> bool:
    try:
        req = urllib.request.Request(target, method="HEAD", headers={"User-Agent": "seo_check/1.0"})
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.status == 200
    except Exception:
        return False


def check(html: str, url: str, all_pages: dict | None = None) -> list:
    f = []
    hi = html.find("</head>")
    head, body = (html[:hi], html[hi:]) if hi > 0 else (html, html)
    if "�" in html or "Ã©" in html or "â€" in html:
        f.append("mojibake")
    m = re.search(r"<html\b[^>]*\blang=\"([^\"]+)\"", html)
    if not m:
        f.append("no html lang")
    if 'name="viewport"' not in head:
        f.append("no viewport")
    title = title_of(head)
    if not title:
        f.append("no title")
    elif len(title) > 60:
        f.append(f"title {len(title)} chars")
    d = meta(head, "name", "description")
    if not d:
        f.append("no description")
    elif len(d) > 160:
        f.append(f"description {len(d)} chars")
    elif len(d) < 50:
        f.append("description short")
    others = [o for o in (meta(head, "property", "og:description"), meta(head, "name", "twitter:description")) if o]
    if d:
        why = cut_off(d, others)
        if why:
            f.append(f"description cut off: {why}")
    f.extend(check_json_ld(html, [d, *others] if d else others))
    c = re.search(r'<link\s+rel="canonical"\s+href="([^"]+)"', head)
    if not c:
        f.append("no canonical")
    elif not c.group(1).startswith(ORIGIN):
        f.append("canonical off-domain")
    elif url and c.group(1) != url:
        # A page may deliberately point at the page it duplicates, as long as that page exists.
        target = c.group(1)
        exists = target in all_pages if all_pages is not None else _head_ok(target)
        if not exists:
            f.append(f"canonical differs: {target}")
    noindex = bool(re.search(r'name="robots"[^>]*noindex', head))
    if not noindex:
        for p in ("og:title", "og:description", "og:url", "og:image", "og:type"):
            if not meta(head, "property", p):
                f.append(f"no {p}")
        img = meta(head, "property", "og:image")
        if img and not img.startswith("https://"):
            f.append("og:image not absolute")
        if not meta(head, "name", "twitter:card"):
            f.append("no twitter:card")
        if 'application/ld+json' not in html:
            f.append("no JSON-LD")
    h1 = re.findall(r"<h1\b", body)
    if len(h1) != 1:
        f.append(f"{len(h1)} h1")
    for im in re.findall(r"<img\b[^>]*>", body):
        if not re.search(r'\balt=', im):
            f.append("img without alt")
            break
    # hreflang reciprocity
    hl = re.findall(r'<link\s+rel="alternate"\s+hreflang="([^"]+)"\s+href="([^"]+)"', head)
    langs = {l: h for l, h in hl}
    if hl:
        if "x-default" not in langs:
            f.append("hreflang without x-default")
        if url and url not in langs.values():
            f.append("hreflang lacks self")
        if all_pages is not None:
            for l, h in hl:
                if l == "x-default":
                    continue
                other = all_pages.get(h)
                if other is None:
                    f.append(f"hreflang target missing: {h}")
                elif url and url not in other:
                    f.append(f"hreflang not reciprocal: {h}")
    if 'rel="icon"' not in head:
        f.append("no favicon link")
    return f


def scan(pages: dict, hreflang_index: dict | None = None) -> dict:
    """{url: findings} for every page: the checks per page, and the titles across them."""
    twins = duplicate_titles(pages)
    found = {}
    for u, h in pages.items():
        found[u] = check(h, u, hreflang_index)
        if u in twins:
            found[u].append("title shared with " + ", ".join(t.replace(ORIGIN, "") for t in twins[u]))
    return found


def local_pages():
    pages = {}
    for p in sorted(SITE.rglob("*.html")):
        rel = p.relative_to(SITE).as_posix()
        if rel in SKIP or rel.startswith("_partials/") or rel.split("/")[0] in GENERATORS:
            continue
        if not rel.endswith("index.html"):
            continue
        url = ORIGIN + "/" + rel[: -len("index.html")]
        pages[url] = p.read_text(encoding="utf-8")
    return pages


def selftest() -> int:
    """Every new check must fail on the fault it exists for, and pass on the sound twin."""
    cases = []
    for bad in ("Cookie consent setup, data processing agreements, and how to.",
                "See your compliance score instantly, and get a.",
                "Find out if you're in scope and what Art.",
                "Cookiesamtykke, privatlivspolitikker og NIS2, skrevet til.",
                "Rechtliche Seiten, Tracker, Datenschutz-Links und.",
                "HTTPS et HSTS, traceurs, liens de confidentialité sur les.",
                "Compare UptimeRobot, Uptime Kuma, and a one-time …",
                "GitHub Desktop shows zero notifications. Here"):
        cases.append((f"cut: {bad[-30:]}", cut_off(bad) is not None))
    longer = "Compare Uptime Kuma and a one-time desktop monitor for simple checks."
    cases.append(("cut: start of a longer summary", cut_off("Compare Uptime Kuma and a one-time desktop.", [longer]) is not None))
    for good in ("What the fines look like, and how to fix it.", "Unread count without logging out and in.",
                 "Virker på alle platforme.", "Free for every site (no account needed.)", "Résultat en quelques secondes."):
        cases.append((f"whole: {good[-30:]}", cut_off(good) is None))
    cases.append(("whole: first sentence of a longer summary", cut_off("One sentence.", ["One sentence. And another."]) is None))

    # The generator must never hide a cut behind a full stop: it stops at a sentence, or says "…".
    from apply_shell import short_desc
    tail = " and much more that does not fit in the space a search result gives a page"
    whole = "This first sentence is long enough to stand alone as the description of the page."
    cases += [
        ("short_desc keeps a whole sentence", short_desc(f"{whole} The second one goes on{tail}{tail}.") == whole),
        ("short_desc keeps a whole question", short_desc(f"{whole[:-1]}? The second one goes on{tail}{tail}.") == whole[:-1] + "?"),
        ("short_desc does not stop at Art.", cut_off(short_desc(f"{whole[:-1]}, and what Art. 21 asks{tail}{tail}.")) == "ends in an ellipsis"),
        ("short_desc marks a cut, so the gate sees it", cut_off(short_desc(f"Cookie consent setup{tail}{tail}{tail}.")) == "ends in an ellipsis"),
        ("short_desc stays within the limit", all(len(short_desc("word " * n)) <= 155 for n in range(25, 60))),
    ]

    page = "<head><title>%s</title>%s</head><body>%s</body>"
    twins = {"/a/": page % ("NIS2 &amp; you", "", ""), "/b/": page % ("NIS2 & You", "", ""), "/c/": page % ("Other", "", "")}
    cases.append(("duplicate title", set(duplicate_titles(twins)) == {"/a/", "/b/"}))
    twins["/b/"] = page % ("NIS2 & You", '<meta name="robots" content="noindex">', "")
    cases.append(("noindex twin does not compete", duplicate_titles(twins) == {}))

    def ld(obj):
        raw = obj if isinstance(obj, str) else json.dumps(obj)
        return check_json_ld(page % ("t", f'<script type="application/ld+json">{raw}</script>', ""))
    ctx = {"@context": "https://schema.org"}
    faq = {**ctx, "@type": "FAQPage", "mainEntity": [
        {"@type": "Question", "name": "Is it free?", "acceptedAnswer": {"@type": "Answer", "text": "Yes."}}]}
    items = [{"@type": "ListItem", "position": n, "name": str(n)} for n in (1, 2)]
    cases += [
        ("JSON-LD that does not parse", bool(ld('{"@type": "Article",}'))),
        ("JSON-LD without @context", bool(ld({"@type": "Article"}))),
        ("JSON-LD without @type", bool(ld({**ctx, "name": "x"}))),
        ("FAQPage without questions", bool(ld({**ctx, "@type": "FAQPage", "mainEntity": []}))),
        ("Question without an answer", bool(ld({**ctx, "@type": "FAQPage", "mainEntity": [{"@type": "Question", "name": "Free?"}]}))),
        ("complete FAQPage", ld(faq) == []),
        ("ItemList misnumbered", bool(ld({**ctx, "@type": "ItemList", "itemListElement": items[1:]}))),
        ("ItemList numbered", ld({**ctx, "@type": "ItemList", "itemListElement": items}) == []),
    ]

    # Whole pages through scan(), the way main() runs it: a check nobody calls finds nothing.
    summary = "GitHub Desktop shows zero notifications. Here's what that means for your workflow."

    def full(name, title="A sound page", desc=summary, block=None):
        url = f"{ORIGIN}/{name}/"
        block = block or json.dumps({**ctx, "@type": "Article", "description": summary})
        og = {"title": title, "description": summary, "url": url, "image": f"{ORIGIN}/og.png", "type": "article"}
        return url, (f'<html lang="en"><head><title>{title}</title><meta name="viewport" content="width=device-width">'
                     f'<meta name="description" content="{desc}"><link rel="canonical" href="{url}">'
                     + "".join(f'<meta property="og:{k}" content="{v}">' for k, v in og.items())
                     + '<meta name="twitter:card" content="summary"><link rel="icon" href="/favicon.ico">'
                     f"<script type='application/ld+json'>{block}</script></head><body><h1>{title}</h1></body></html>")

    def found(*pages):
        return list(scan(dict(pages)).values())
    half = json.dumps({**ctx, "@type": "Article", "description": "GitHub Desktop shows zero notifications. Here"})
    cases.append(("page: sound page has no findings", found(full("a")) == [[]]))
    for name, faulty, expected in (
            ("cut description", full("a", desc="Cookie consent setup, data processing agreements, and how to."), "description cut off"),
            ("JSON-LD that does not parse", full("a", block="{bad}"), "JSON-LD does not parse"),
            ("cut JSON-LD description", full("a", block=half), "JSON-LD description cut off: is the start of")):
        [findings] = found(faulty)
        cases.append((f"page: {name}", len(findings) == 1 and findings[0].startswith(expected)))
    cases.append(("page: shared title on both pages", found(full("a"), full("b"), full("c", title="Another page"))
                  == [["title shared with /b/"], ["title shared with /a/"], []]))
    failed = [name for name, passed in cases if not passed]
    for name in failed:
        print(f"SELFTEST FAILED  {name}")
    print(f"selftest: {len(cases)} cases, {len(failed)} failed")
    return 1 if failed else 0


def main():
    if "--selftest" in sys.argv:
        sys.exit(selftest())
    if "--url" in sys.argv:
        urls = [a for a in sys.argv[sys.argv.index("--url") + 1 :] if a.startswith("http")]
        pages = {}
        for u in urls:
            req = urllib.request.Request(u, headers={"User-Agent": "seo_check/1.0"})
            with urllib.request.urlopen(req, timeout=20) as r:
                pages[u] = r.read().decode("utf-8", "replace")
        hreflang_index = None
    else:
        pages = local_pages()
        hreflang_index = {u: set(re.findall(r'hreflang="[^"]+"\s+href="([^"]+)"', h[: h.find("</head>")])) for u, h in pages.items()}
    bad = 0
    summary = Counter()
    for u, findings in scan(pages, hreflang_index).items():
        if findings:
            bad += 1
            summary.update(re.sub(r"(cut off|does not parse|shared with).*", r"\1",
                                  re.sub(r" \d+ chars", " too long", x)) for x in findings)
            if VERBOSE or len(pages) <= 12:
                print(u.replace(ORIGIN, "") or "/", "->", "; ".join(findings))
    print(f"\n{len(pages)} pages checked, {bad} with findings")
    for k, v in summary.most_common():
        print(f"  {v:4d}  {k}")
    sys.exit(min(bad, 125))


if __name__ == "__main__":
    main()
