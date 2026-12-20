#!/usr/bin/env python3
"""Saml den offentlige deploy-tre fra site/ ud fra en positivliste.

    python3 tools/build_public_tree.py                 # site/ -> site-dist/
    python3 tools/build_public_tree.py --out /tmp/pub --quiet

Kilde-træet i site/ er fuldt af interne ting — strategidokumenter, budget,
driftsscripts, forskningsnoter og et par af søskeprodukter. Cloudflare Pages
uploader hele mappeindholdet, så alt i site/ er offentligt tilgængeligt.
Derfor kopierer dette script kun det, der er godkendt som offentligt, og
lader resten blive i repoet.

Exit code 1 hvis en godkendt sti mangler i kilden, så en slettet side ikke
kan forsvinde lydløst ud af det publicerede træ.
"""
import argparse
import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SITE = ROOT / "site"

# Topniveau-filer der er en del af det publicerede websted.
PUBLIC_FILES = (
    "_headers",
    "_redirects",
    "404.html",
    "apple-touch-icon.png",
    "favicon.ico",
    "favicon.svg",
    "humans.txt",
    "icon-192.png",
    "icon-512.png",
    "icon-512-maskable.png",
    "index.html",
    "llms-full.txt",
    "llms.txt",
    "robots.txt",
    "search-index.json",
    "site.webmanifest",
    "sitemap.xml",
    "update.json",
)

# Topniveau-mapper der er en del af det publicerede websted.
PUBLIC_DIRS = (
    ".well-known",
    "_partials",
    "api",
    "assets",
    "badge",
    "blog",
    "book",
    "check-eu-compliance",
    "checklist",
    "cli",
    "cmp-comparison",
    "compare",
    "consent-mode-v2-check",
    "cookie-banner-check",
    "cookie-policy-generator",
    "da",
    "de",
    "deskuptime",
    "devnotify",
    "downloads",
    "eaa-checklist",
    "es",
    "extension",
    "fr",
    "gdpr-compliance-check",
    "gdpr-fine-calculator",
    "gdpr-scanner-free",
    "guides",
    "how-it-works",
    "images",
    "impressum-generator",
    "nis2-checklist",
    "plugin",
    "privacy",
    "privacy-policy-generator",
    "regex",
    "refund-policy-generator",
    "sample",
    "scan",
    "search",
    "shared",
    "support",
    "template",
    "terms",
    "terms-of-service-generator",
    "tools",
    "transmute",
)
# `pricing`, `pro`, `store` og `vs` er med vilje IKKE på listen. Salget blev lukket
# 22/11-2026, siderne er slettet, og hver sti er en 301 i `_redirects`. En side der
# kommer tilbage under et af de navne bliver ikke publiceret, og
# `check_public_tree.py` og `check_cta.py` er røde hvis den ligger i træet.

# Stier der skal overleve uændret. Hvis en af dem mangler i kilden, stopper
# scriptet, så en tabt side aldrig udgiver stilt.
REQUIRED = (
    "index.html",
    "da/index.html",
    "de/index.html",
    "fr/index.html",
    "scan/index.html",
    "plugin/index.html",
    "privacy/index.html",
    "assets/site.css",
    "assets/site.js",
    "sitemap.xml",
    "robots.txt",
    "_headers",
    "_redirects",
)

# Umami (stats.mahoje.dk, selvhostet, cookieløs, EU) sættes ind i <head> på
# hver publiceret side her i bygget og ikke i site/. Grunden er at
# hermes-passiv læser site/deskuptime/ og site/assets/ direkte ind i
# deskuptime.com, som har sit eget Umami-site. Lå scriptet i kilden, ville
# deskuptime.com tælle sine besøg som eucomplypro.com. Nye sider får det
# automatisk, fordi alt HTML i det publicerede træ går igennem her.
# Website-id'et er offentligt. `data-domains` holder forhåndsvisninger og
# lokale kørsler ude af tallene. Umami har ingen init-stub: scriptet sender
# selv sidevisningen. Hændelserne (udgående links, filhentninger, formularer)
# kommer fra assets/site-events.js, som er en fil fordi det er den, CSP'en og
# cachen kender.
#
# Umami gemmer hele querystrengen. `umamiBeforeSend` skærer den ned til utm_*
# og ref før noget forlader browseren, gør referreren til sti (egen vært) eller
# origin + sti og dropper en gentagen sidevisning af samme sti (Umami tæller
# også replaceState). Den er et inline-script med vilje: en fil kan blive
# blokeret eller ikke indlæst, og så sender trackeren querystrengen som den er.
# CSP'en tillader inline-scripts. Funktionen skal stå præcis som her; porten
# `check_analytics.py` kører den.
UMAMI_SRC = "https://stats.mahoje.dk/s.js"
UMAMI_WEBSITE_ID = "9a366f4b-1fa7-4147-9e2d-1527617bf470"
UMAMI_DOMAIN = "eucomplypro.com"
UMAMI_EVENTS_SRC = "/assets/site-events.js"
UMAMI_BEFORE_SEND = """(function () {
  var last = null;
  window.umamiBeforeSend = function (type, payload) {
    try {
      var u = new URL(payload.url, location.origin), keep = new URLSearchParams();
      u.searchParams.forEach(function (v, k) { if (/^utm_/i.test(k) || k.toLowerCase() === 'ref') keep.set(k, v); });
      var q = keep.toString();
      payload.url = u.pathname + (q ? '?' + q : '');
    } catch (e) { return false; }
    if (payload.referrer) {
      try {
        var r = new URL(payload.referrer, location.origin);
        payload.referrer = r.origin === location.origin ? r.pathname : r.origin + r.pathname;
      } catch (e) { delete payload.referrer; }
    }
    if (!payload.name) { if (payload.url === last) return false; last = payload.url; }
    return payload;
  };
})();"""
UMAMI_SCRUB = f"<script>\n{UMAMI_BEFORE_SEND}\n</script>\n"
UMAMI_LOADER = (
    f'<script defer src="{UMAMI_SRC}" data-website-id="{UMAMI_WEBSITE_ID}" '
    f'data-domains="{UMAMI_DOMAIN}" data-before-send="umamiBeforeSend"></script>\n'
)
UMAMI_EVENTS = f'<script defer src="{UMAMI_EVENTS_SRC}"></script>\n'
UMAMI_TAG = UMAMI_SCRUB + UMAMI_LOADER + UMAMI_EVENTS
HEAD_END = re.compile(r"</head>", re.I)

# Kun **kørende** kode tæller som tag. Adgangen måles på selve `<script>`-tagget
# med dette sites website-id, ikke på URL'en i teksten:
#
#   - URL nævnt i prosa eller et kodeblok: slår *injektionen* fra, fordi
#     betingelsen nedenfor så er sand. Siden får ingen tag, og læses som
#     "besøgende der ikke blev talt" — præcis den læsning porten
#     `check_analytics.py` findes for at forhindre.
#   - et tag med et andet website-id tæller ikke: besøgene ville havne på et
#     andet site.
LOADER_RE = re.compile(
    r"<script\b[^>]*\bsrc=[\"']" + re.escape(UMAMI_SRC) + r"[\"'][^>]*\bdata-website-id=[\"']"
    + re.escape(UMAMI_WEBSITE_ID) + r"[\"']",
    re.I,
)
EVENTS_RE = re.compile(r"<script\b[^>]*\bsrc=[\"']" + re.escape(UMAMI_EVENTS_SRC) + r"[\"']", re.I)
# Scrubberen tæller kun som et inline-script der *tildeler* funktionen.
SCRUB_RE = re.compile(r"<script>[^<]*window\.umamiBeforeSend\s*=\s*function", re.I)
BEFORE_SEND_ATTR_RE = re.compile(r"\bdata-before-send=[\"']umamiBeforeSend[\"']")


def has_analytics(html: str) -> bool:
    """True når siden faktisk kører taggen: scrubber FØR tracker (med attributten), og hændelsesfil."""
    loader = LOADER_RE.search(html)
    scrub = SCRUB_RE.search(html)
    if not (loader and scrub and EVENTS_RE.search(html)):
        return False
    opening = html[loader.start():html.find(">", loader.start())]
    return bool(BEFORE_SEND_ATTR_RE.search(opening)) and scrub.start() < loader.start()


def _remove(html: str, regex: "re.Pattern[str]") -> str:
    """Slet det `<script>…</script>`-tag (og dets linjeskift), som regex rammer. Intet tag: uændret."""
    found = regex.search(html)
    if not found:
        return html
    start = html.rfind("<script", 0, found.end())
    close = html.find("</script>", found.end())
    if close == -1:
        return html
    end = close + len("</script>")
    if html[end:end + 1] == "\n":
        end += 1
    return html[:start] + html[end:]


def with_analytics(html: str) -> str:
    """Sæt Umami ind lige før </head>. Sider uden <head> (partials) røres ikke.

    Idempotent på de **kørende** tags, ikke på URL-strengen. Så en side der
    nævner scriptet i en artikel om analytics stadig får sin egen tag, og en
    side med kun nogle af de tre tags (eller dem i den forkerte rækkefølge)
    får dem erstattet af hele sættet. Scrubberen står altid foran trackeren.
    """
    if not HEAD_END.search(html) or has_analytics(html):
        return html
    for regex in (SCRUB_RE, LOADER_RE, EVENTS_RE):
        html = _remove(html, regex)
    return HEAD_END.sub(lambda m: UMAMI_TAG + m.group(0), html, count=1)


# Også inde i en godkendt mappe er der interne filer. Navnene her er nævnt
# eksplicit, så det er læsbart hvad der er holdt ude.
INTERNAL_SUFFIXES = (".md", ".sh", ".py", ".toml", ".log", ".bak", ".env")
INTERNAL_NAMES = (".DS_Store", ".gitignore", ".gitattributes", "thumbs.db")
INTERNAL_PARTS = (
    "POSTS",
    "ops",
    "deliverables",
    "gumroad",
    "__pycache__",
    "node_modules",
    ".deploy-staging",
)


def is_internal(path: Path, root: Path):
    relative = path.relative_to(root)
    for part in relative.parts[:-1]:
        if part in INTERNAL_PARTS or part.startswith(".env"):
            return f"intern mappe ({part})"
    name = path.name
    if name in INTERNAL_NAMES:
        return "intern filnavn"
    if name.startswith(".env"):
        return "miljøfil"
    lowered = name.lower()
    for suffix in INTERNAL_SUFFIXES:
        if lowered.endswith(suffix):
            return f"intern endelse ({suffix})"
    return None


def collect(source: Path) -> tuple[list[Path], list[tuple[Path, str]]]:
    keep: list[Path] = []
    drop: list[tuple[Path, str]] = []
    for name in PUBLIC_FILES:
        path = source / name
        if path.is_file():
            keep.append(path)
    for name in PUBLIC_DIRS:
        base = source / name
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*")):
            if path.is_symlink():
                drop.append((path, "symlink"))
            elif path.is_file():
                reason = is_internal(path, source)
                (drop.append((path, reason)) if reason else keep.append(path))
    return keep, drop


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--site", default=str(SITE))
    parser.add_argument("--out", default=str(ROOT / "site-dist"))
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args()

    source = Path(args.site).resolve()
    target = Path(args.out).resolve()

    if not source.is_dir():
        print(f"FEJL: kildemappe findes ikke: {source}")
        return 1

    keep, drop = collect(source)
    relative = {path.relative_to(source).as_posix() for path in keep}

    missing = [path for path in REQUIRED if path not in relative]
    if missing:
        for path in missing:
            print(f"FEJL: godkendt sti mangler i kilden: {path}")
        return 1

    if target.exists():
        shutil.rmtree(target)
    target.mkdir(parents=True)

    for path in keep:
        destination = target / path.relative_to(source)
        destination.parent.mkdir(parents=True, exist_ok=True)
        if path.suffix.lower() == ".html":
            text = path.read_text(encoding="utf-8", errors="surrogateescape")
            destination.write_text(with_analytics(text), encoding="utf-8", errors="surrogateescape", newline="")
            shutil.copystat(path, destination)
        else:
            shutil.copy2(path, destination)

    if args.quiet:
        print(f"{len(keep)} offentlige filer -> {target}")
        return 0

    known = set(PUBLIC_FILES) | set(PUBLIC_DIRS)
    unknown = sorted(
        entry.name
        for entry in source.iterdir()
        if entry.name not in known and entry.name not in {".DS_Store", ".git", ".gitignore"}
    )

    print(f"Kilde:  {source}")
    print(f"Output: {target}")
    print(f"{len(keep)} filer kopieret, {len(drop)} interne udeladt")
    if unknown:
        print("  Ikke på listen, holdt ude — tilføj dem i PUBLIC_FILES/PUBLIC_DIRS hvis de er offentlige:")
        print(f"    {', '.join(unknown)}")
    grouped: dict[str, list[str]] = {}
    for path, reason in drop:
        grouped.setdefault(reason, []).append(path.relative_to(source).as_posix())
    for reason in sorted(grouped):
        names = grouped[reason]
        shown = ", ".join(sorted(names)[:6])
        more = f" (+{len(names) - 6} flere)" if len(names) > 6 else ""
        print(f"  holdt ude — {reason}: {shown}{more}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
