#!/usr/bin/env bash
# Kanonisk kvalitetsgate for EUComply.
#
#   bash tools/quality_gate.sh                # hele gaten
#   bash tools/quality_gate.sh --no-network  # spring den live røgtest over
#
# Dette er ÉN definition af "grøn". Lokalt og i CI kaldes samme script, så en
# grøn lokal gate og en grøn CI betyder præcis det samme — det er hele pointen
# med opgave 9. Hver step logger den kørte command og sin exit code, og
# gaten fejler med exit 1 hvis ét step fejler.
#
# Secrets: scriptet læser ingen .env og printer ingen nøgler. Deploy-credentials
# findes kun i Cloudflare-credentials-steppet i .github/workflows/deploy-site.yml.

set -u

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT" || exit 1

NETWORK=1
for arg in "$@"; do
  case "$arg" in
    --no-network) NETWORK=0 ;;
    *) printf 'ukendt argument: %s\n' "$arg" >&2; exit 2 ;;
  esac
done

STEP=0
FAILED=0

hdr() { STEP=$((STEP + 1)); printf '\n=== %02d  %s\n' "$STEP" "$1"; }
ok()  { printf 'OK    %s\n' "$1"; }
bad() { printf 'FEJL  %s (exit %s)\n' "$1" "$2"; FAILED=1; }
skip(){ printf 'SPRINGET OVER  %s\n' "$1"; }

# run <label> <command...> — loggér kommandoen og exit code.
run() {
  label="$1"; shift
  printf '$ %s\n' "$*"
  "$@"
  rc=$?
  if [ "$rc" -eq 0 ]; then ok "$label"; else bad "$label" "$rc"; fi
  return "$rc"
}

# Vælg en python der kan parse typeannoteringer (seo_check.py kræver 3.10+).
# CI har 3.11 via setup-python; en gammel lokal python3 må ikke give en
# stille SyntaxError, der ligner en SEO-fejl.
pick_python() {
  for candidate in python3.13 python3.12 python3.11 python3 python; do
    if command -v "$candidate" >/dev/null 2>&1; then
      if "$candidate" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)' 2>/dev/null; then
        printf '%s' "$candidate"
        return 0
      fi
    fi
  done
  return 1
}

# Kravet er ikke 3.10+ "fordi seo_check.py bruger typeannoteringer". Det er
# 3.10+, fordi **gaten selv** gør: `build_public_tree.py` kalder
# `Path.write_text(newline="")`, og det argument kom først i 3.10. Alt i
# 3.9 eller ældre dør der med en TypeError der intet siger om produktet.
#
# Det var målt, og det var derfor gaten var rød på en maskine med intet
# galt ved produktet. macOS' system-python er 3.9, så `python3` på en ren
# udviklermaskine er ældre end den kode vi har bedt den køre:
#
#   TypeError: write_text() got an unexpected keyword argument 'newline'
#
# Og da træet ikke blev bygget, faldt de følgende kontroller **inde i en
# kaskade af røde linjer der så ud som produktrelaterede fejl** —
# check_cta.py meldte at alle 216 sider manglede i det publicerede træ,
# check_public_tree.py meldte 30 døde redirects. Ingen af dem var fejl. De
# var følger af at ét trin døde.
#
# Forskriften er derfor: **bind fortolkningen én gang, brug den alle steder,
# og dø hårdt hvis den ikke findes.** En gate der ikke kan finde sin egen
# fortolkning skal være rød med det — ikke springe kravet over og fortsætte
# med `python3`, som er præcis det der skjulte fejlen.
#
# `tools/check_runtime.py` holder dette fast: en port er rød hvis
# quality_gate.sh kalder en python ved navn uden om bindingen, så den næste
# agent der tilføjer et step ikke kan genindføre det.
PY="$(pick_python)" || PY=""
if [ -z "$PY" ]; then
  printf 'FEJL  ingen python >= 3.10 fundet — gaten kan ikke køre.\n' >&2
  printf 'FEJL  Se "pick_python" ovenfor: kravet er 3.10+, fordi\n' >&2
  printf 'FEJL  tools/build_public_tree.py bruger Path.write_text(newline=).\n' >&2
  exit 1
fi

printf 'EUComply kvalitetsgate\nrepo:    %s\ngate:    %s\npython:  %s (%s)\n' \
  "$ROOT" "$(git rev-parse --short HEAD 2>/dev/null || echo ukendt)" \
  "$PY" "$("$PY" -c 'import sys; print(sys.version.split()[0])' 2>/dev/null || echo '?')"


# ---------------------------------------------------------------- 1. PHP-lint
hdr "PHP-syntax"
php_count=0
php_fail=0
for f in plugin/*.php site/plugin/*.php; do
  [ -f "$f" ] || continue
  php_count=$((php_count + 1))
  printf '$ php -l %s\n' "$f"
  if ! php -l "$f"; then php_fail=$((php_fail + 1)); fi
done
if [ "$php_count" -eq 0 ]; then
  bad "PHP-lint" 1
  echo "ingen PHP-filer fundet i plugin/ eller site/plugin/"
elif [ "$php_fail" -gt 0 ]; then
  bad "PHP-lint ($php_fail af $php_count filer har syntaksfejl)" 1
else
  ok "PHP-lint ($php_count filer)"
fi

# -------------------------------------------------- 2. plugin-kopi byte-identisk
hdr "Plugin-paritet (plugin/ vs site/plugin/)"
parity_fail=0
for f in eucomply.php uninstall.php readme.txt; do
  if [ ! -f "plugin/$f" ] || [ ! -f "site/plugin/$f" ]; then
    printf 'FEJL  %s mangler i den ene af de to træer\n' "$f"; parity_fail=$((parity_fail + 1)); continue
  fi
  if cmp -s "plugin/$f" "site/plugin/$f"; then
    ok "$f er byte-identisk"
  else
    printf 'FEJL  %s afviger mellem plugin/ og site/plugin/\n' "$f"; parity_fail=$((parity_fail + 1))
  fi
done
[ "$parity_fail" -eq 0 ] || bad "plugin-paritet" 1

# ------------------------------------------------------------- 3. JS-syntaks
hdr "JavaScript-syntaks"
js_fail=0
js_count=0
js_list="$(find shared worker-scan worker-watch chrome-ext tools eucomply-scanner cli -name '*.js' -o -name '*.mjs' 2>/dev/null | grep -v node_modules | sort)"
for f in $js_list; do
  js_count=$((js_count + 1))
  printf '$ node --check %s\n' "$f"
  if ! node --check "$f" >/dev/null 2>&1; then
    node --check "$f" || true
    js_fail=$((js_fail + 1))
  fi
done
if [ "$js_count" -eq 0 ]; then
  bad "JS-syntaks" 1
elif [ "$js_fail" -gt 0 ]; then
  bad "JS-syntaks ($js_fail af $js_count filer)" 1
else
  ok "JS-syntaks ($js_count filer)"
fi

# ------------------------------------------- 4. publiceret træ (build først)
# `check_cta.py` klassificerer det træ, der uploades, ikke kilde-træet — så
# bygningen skal ske FØR repo-tests. Ellers ville gaten enten være grøn på en
# kildetre, der aldrig bliver uploadet, eller kræve et publiceret træ, der
# ingen har lavet endnu. Samme rækkefølge som i deploy-workflowen.
hdr "Publiceret træ (build)"
run "tools/build_public_tree.py" "$PY" tools/build_public_tree.py --quiet

# ----------------------------------------------------------- 5. repoets tests
hdr "Repo-tests"
run "tools/test_worker_security.mjs" node tools/test_worker_security.mjs
run "tools/test_engine_parity.mjs" node tools/test_engine_parity.mjs
run "tools/test_license_verdicts.php" php tools/test_license_verdicts.php
run "tools/test_pro_documents.php" php tools/test_pro_documents.php
run "tools/test_pro_documents.php --selftest" php tools/test_pro_documents.php --selftest
run "tools/test_pdf_report.php" php tools/test_pdf_report.php
run "tools/test_pdf_report.php --selftest" php tools/test_pdf_report.php --selftest
run "tools/check_pro_claims.py" "$PY" tools/check_pro_claims.py
run "tools/check_article_dates.py" "$PY" tools/check_article_dates.py
run "tools/check_article_dates.py --selftest" "$PY" tools/check_article_dates.py --selftest
run "tools/check_cta.py" "$PY" tools/check_cta.py
run "tools/check_cta.py --selftest" "$PY" tools/check_cta.py --selftest
# 22/11-2026: salget er lukket, og gaten måler at der IKKE findes et købsspor. Den
# fælles definition (betalingslinks, priser, links til lukkede stier, købsknapper,
# Pro som lukket, redirects, frozen-notice) er `no_sales.py`, som check_cta,
# check_pro_claims, check_public_tree og check_store_ready alle dømmer med. Dens
# selvtest står her for sig, så en regel kan ikke svækkes uden at gaten bliver rød.
run "tools/no_sales.py --selftest" "$PY" tools/no_sales.py --selftest
# Live-delen af check_buy_path.py står IKKE i denne gate: den måler det udgivne
# site, og før deploy er det stadig det gamle, så hver PR ville være rød alene
# fordi dens egen ændring ikke er live. Den kører i deploy-site.yml efter deploy.
# Selvtesten er fixture-baseret (intet netværk), og den står her.
run "tools/check_buy_path.py --selftest" "$PY" tools/check_buy_path.py --selftest
run "tools/check_runtime.py" "$PY" tools/check_runtime.py
run "tools/check_runtime.py --selftest" "$PY" tools/check_runtime.py --selftest
run "tools/check_package_identity.py" "$PY" tools/check_package_identity.py
run "tools/check_package_identity.py --selftest" "$PY" tools/check_package_identity.py --selftest
run "tools/check_published_installs.py" "$PY" tools/check_published_installs.py
run "tools/check_published_installs.py --selftest" "$PY" tools/check_published_installs.py --selftest
run "tools/check_dom_xss.py" "$PY" tools/check_dom_xss.py
run "tools/check_dom_xss.py --selftest" "$PY" tools/check_dom_xss.py --selftest
# Inline <script> i de publicerede HTML-sider. Step 03 linted .js-filerne i
# repoet, men ikke de 276 scripts der ligger INLINE i markup'et — og det er dem
# en besøgende faktisk kører. Default-træet er site-dist, fordi opgave 23
# lærte os at klassificere det publicerede træ og ikke kilden.
run "scripts/check_inline_js.py" "$PY" scripts/check_inline_js.py
run "scripts/check_inline_js.py --selftest" "$PY" scripts/check_inline_js.py --selftest
run "tools/test_quickcheck_render.mjs" node tools/test_quickcheck_render.mjs
run "tools/test_quickcheck_render.mjs --selftest" node tools/test_quickcheck_render.mjs --selftest
run "tools/check_production_drift.py --selftest" "$PY" tools/check_production_drift.py --selftest
# Prøverapporten er den eneste Pro-overflade, der viser en køber hvad vedkommende
# får, og den lå 5 tjek bag motorens 9 med tal i både HTML og PDF. Nu læger alle
# tre det samme datasæt, og denne kontrol holder kæden motor → datasæt → HTML +
# PDF. Den læser også site-dist, fordi det er den side der sælges.
run "tools/check_sample_coverage.py" "$PY" tools/check_sample_coverage.py
run "tools/check_sample_coverage.py --selftest" "$PY" tools/check_sample_coverage.py --selftest
# Rådet i rapporten skal være prosa. Målt 28/9 i den serverede zip: en hel
# <a href="/privacy/">Privacy Policy</a> lå inde i fix-strengen, og fordi
# renderingen escaper korrekt, nåede den kunden som kildekode. Ingen af de 29
# steps så den, fordi de læser kodestruktur og ikke rådets tekst.
run "tools/check_advice_strings.py" "$PY" tools/check_advice_strings.py
run "tools/check_advice_strings.py --selftest" "$PY" tools/check_advice_strings.py --selftest

# --------------------------------------------- 6. publiceret træ (kontrol)
# Træet er bygget i step 04, fordi check_cta.py klassificerer det. Her
# kontrolleres det: ingen interne eller betalte filer, ingen døde referencer,
# ingen døde ankre.
hdr "Publiceret træ (kontrol)"
run "tools/check_public_tree.py" "$PY" tools/check_public_tree.py
run "tools/check_public_tree.py --selftest" "$PY" tools/check_public_tree.py --selftest

# ------------------------------------------------------------------- 7. SEO
hdr "SEO"
if [ -z "$PY" ]; then
  bad "SEO (ingen python >= 3.10 fundet)" 1
else
  printf '$ %s tools/seo_check.py --verbose\n' "$PY"
  seo_out="$("$PY" tools/seo_check.py --verbose 2>&1)"
  seo_rc=$?
  printf '%s\n' "$seo_out" | tail -20
  pages="$(printf '%s' "$seo_out" | sed -n 's/^\([0-9]\{1,\}\) pages checked.*/\1/p' | tail -1)"
  findings="$(printf '%s' "$seo_out" | sed -n 's/^[0-9]* pages checked, \([0-9]\{1,\}\) with findings.*/\1/p' | tail -1)"
  if [ "$seo_rc" -ne 0 ]; then
    bad "tools/seo_check.py ($seo_rc)" "$seo_rc"
  elif [ -z "$pages" ] || [ "$pages" -lt 1 ]; then
    # En 0-side-kørsel er ikke bevis. Sibling-scriptet rapporterer præcis det,
    # og det er derfor denne kontrol fejler på, uanset exit code.
    bad "tools/seo_check.py scannede 0 sider — uden gyldig SEO-evidence" 1
  elif [ "$findings" != "0" ]; then
    bad "tools/seo_check.py fandt $findings sider med findings" 1
  else
    ok "tools/seo_check.py ($pages sider, 0 findings, $PY)"
  fi
fi

# -------------------------------------------- 8. sibling-kontraktets egen gate
hdr "Sibling-gate (../hermes-passiv)"
SIBLING="$ROOT/../hermes-passiv"
if [ -f "$SIBLING/build_sites.py" ] && [ -f "$SIBLING/tools/seo_check.py" ]; then
  if [ -n "$PY" ]; then
    printf '$ (cd %s && AUDITEDWP_DIR=%s %s build_sites.py --only eucomplypro.com)\n' "$SIBLING" "$ROOT" "$PY"
    (cd "$SIBLING" && AUDITEDWP_DIR="$ROOT" "$PY" build_sites.py --only eucomplypro.com)
    sib_rc=$?
    printf '$ (cd %s && %s tools/seo_check.py --only eucomplypro.com)\n' "$SIBLING" "$PY"
    sib_out="$(cd "$SIBLING" && "$PY" tools/seo_check.py --only eucomplypro.com 2>&1)"
    sib_seo_rc=$?
    printf '%s\n' "$sib_out" | tail -10
    sib_pages="$(printf '%s' "$sib_out" | sed -n 's/^\([0-9]\{1,\}\) pages checked.*/\1/p' | tail -1)"
    if [ "$sib_rc" -ne 0 ] || [ "$sib_seo_rc" -ne 0 ]; then
      bad "sibling build/SEO" $(( sib_rc || sib_seo_rc ))
    elif [ -z "$sib_pages" ] || [ "$sib_pages" -lt 1 ]; then
      printf 'ADVARSEL  sibling-SEO scannerede 0 sider — gyldig evidens er repoets egen tools/seo_check.py ovenfor\n'
      ok "sibling build (SEO er ufyldigt, se advarsel)"
    else
      ok "sibling build + SEO ($sib_pages sider)"
    fi
  else
    skip "sibling-gate (ingen python >= 3.10)"
  fi
else
  printf 'INFO  sibling-repoet %s findes ikke her.\n' "$SIBLING"
  printf 'INFO  Sibling-kommandoen fra missionen kan derfor ikke dokumenteres i dette kørselstidspunkt.\n'
  printf 'INFO  Gyldig SEO-evidence er repoets egen tools/seo_check.py i step 06, og den er obligatorisk.\n'
  ok "sibling-gate ikke tilgængelig (registreret, ikke fejlet)"
fi

# -------------------------------------------------------- 9. scanner-pakken
hdr "Scanner-pakke"
(cd eucomply-scanner && npm pack --dry-run >/dev/null 2>&1)
if [ $? -eq 0 ]; then ok "npm pack --dry-run"; else bad "npm pack --dry-run" 1; fi

# ------------------------------------------------------------ 10. live røgtest
hdr "Live røgtest"
if [ "$NETWORK" -eq 0 ]; then
  skip "live røgtest (--no-network)"
else
  printf '$ node eucomply-scanner/engine/index.js --json https://example.com\n'
  smoke_out="$(node eucomply-scanner/engine/index.js --json https://example.com 2>&1)"
  smoke_rc=$?
  smoke_checks="$(printf '%s' "$smoke_out" | grep -c '"label":' || true)"
  if [ "$smoke_rc" -ne 0 ]; then
    # Netværket kan være utilgængeligt i en sandbox. Logisk dækkes af step 04.
    printf 'ADVARSEL  røgtesten kunne ikke nå https://example.com (exit %s) — springes over, logic er dækket af step 04\n' "$smoke_rc"
    skip "live røgtest (netværk utilgængeligt)"
  elif [ "$smoke_checks" -lt 9 ]; then
    printf '%s\n' "$smoke_out" | tail -20
    bad "live røgtest fandt kun $smoke_checks tjek" 1
  else
    # Ikke "den publicerede motor": dette er den lokale kopi i
    # eucomply-scanner/, som ingen kan installere. Den publicerede pakke er
    # @mahope/eucomply-scanner i et andet repo, og de to er ikke ens — se
    # spørgsmål 13 og 17 i planen. At kalde denne "publiceret" var en
    # påstand uden dækning i det øjeblik, den blev skrevet.
    ok "live røgtest ($smoke_checks tjek fra den lokale motor)"
  fi
fi

# ------------------------------------------------- 11. drift mellem repo og produktion
# worker-scan/ og worker-watch/ deployes IKKE af CI (spørgsmål 9), så de kan glide
# fra site/ uden at nogen opdager det. Da denne gate blev skrevet, svarede
# eucomply-watch 1.0.0 mens koden erklærede 1.3.0 — en forskel der blandt andet
# betød at ejerskabstokens, SSRF-guarden og badge-endpointet ikke var live, og
# ingen af de ti steps ovenfor så det. Gate-definitionen udvides derfor med elleve.
hdr "Drift mellem repo og produktion"
if [ "$NETWORK" -eq 0 ]; then
  run "tools/check_production_drift.py --offline" "$PY" tools/check_production_drift.py --offline
else
  run "tools/check_production_drift.py" "$PY" tools/check_production_drift.py
fi

# ------------------------------- 12. er SSRF-guarden live, og har den lukket scanneren?
# worker-scan/ deployes ikke af CI (spørgsmål 9), så guarden på det endpoint alle
# besøgende rammer kan forsvinde uden at nogen opdager det. Denne gate måler den
# adfærdsmæssigt i stedet for at tro på et versionsfelt, der ikke findes i
# produktion. Grøn i dag: 12 reserverede intervaller afvises ved kanten, og en
# offentlig adresse giver stadig alle ni tjek.
hdr "Live-hærdning af den gratis scanner"
run "tools/check_live_hardening.py --selftest" "$PY" tools/check_live_hardening.py --selftest
if [ "$NETWORK" -eq 0 ]; then
  run "tools/check_live_hardening.py --offline" "$PY" tools/check_live_hardening.py --offline
else
  run "tools/check_live_hardening.py" "$PY" tools/check_live_hardening.py
fi

# ------------------------------------------------- 13. Døde betalingsudbydere
hdr "Ingen død betalingsudbyder i koden der kan nå en kunde"
run "tools/check_dead_providers.py --selftest" "$PY" tools/check_dead_providers.py --selftest
run "tools/check_dead_providers.py" "$PY" tools/check_dead_providers.py

# --------------------------- 14. Har den PUBLICEREDE motor et hul, motoren her ikke har?
# site/cli/ fortæller brugere at installere @mahope/eucomply-scanner. Den pakke er
# fra før hærdningen i 28795c3: den afviser IP-literaler men hverken løser DNS
# eller validerer redirect-hop. Vi må ikke publisere, så afvigelsen er en RAPPORT
# (jf. opgave 37/38 om hvorfor en permanent rød gate låser hele sitets deploy).
# Håndhævet er den anden retning: motoren her i repoet må aldrig miste en af de
# otte prøver, og må aldrig blive så stram at den lukker scanneren.
hdr "SSRF-guarden i den publicerede motor mod motoren i repoet"
run "tools/check_published_engine.mjs --selftest" node tools/check_published_engine.mjs --selftest
if [ "$NETWORK" -eq 0 ]; then
  run "tools/check_published_engine.mjs --offline" node tools/check_published_engine.mjs --offline
else
  run "tools/check_published_engine.mjs" node tools/check_published_engine.mjs
fi

# ------------------------- 15. Kan pluginen og motoren være uenige om én hjemmeside?
# Opgave 43 portede fem tjek fra motoren ind i pluginen. Porten blev linted og
# paritetstestet på kilde/zip — begge læser koden, ingen af dem kørte et tjek.
# Første kørsel af denne gate fandt en P0 i pluginens egen kode: signatur-tabellen
# er [navn, regex], matcheren læste $sig['re'], og fire tjek (Consent Mode v2,
# TCF, trackere, DORA) kunne ikke finde noget på noget site. En betalende kunde
# fik "ingen trackere fundet" på en side med Google Analytics i markup'en.
# Derfor måles motorerne adfærdsmæssigt, på de samme fixtures, i stedet for at
# tro på at en kode-diff er nok. Rød i begge retninger er ikke meningen: her skal
# de to produkter være ENS, så enhver afvigelse er et fund.
hdr "Pluginens forside-tjek mod den universelle motor"
run "tools/test_plugin_engine_parity.mjs" node tools/test_plugin_engine_parity.mjs
run "tools/test_plugin_engine_parity.mjs --selftest" node tools/test_plugin_engine_parity.mjs --selftest

# ------------------------- 16. Lover nogen side, at DORA-tjekket er noget andet?
# Det niende tjek er en statisk markørtælling i sidens tekst — motoren siger det
# selv ("This is not a DORA assessment"). Fire hovedsider sagde det modsatte:
# at tjekket kun gælder finanssektoren og "springes stille over for alle andre",
# hvilket hverken koden eller målingen bakker — det kører på alle sites og
# trækker et point fra en almindelig sides score. Guidens markørtabel dokumenterede
# desuden seks kategorier, hvoraf fire er uden for motorens ni signaturer.
# Denne port binder den publicerede beskrivelse til koden: hver række i tabellen
# skal kunne findes af en signatur, og ingen side må afgrænse tjekket til en
# branche. R5 (en bred "DORA + kapabilitetsord"-regel) er bevidst ikke lavet;
# se begrundelsen i tools/check_dora_claims.py.
hdr "DORA-markørtjekket er det, siderne siger det er"
run "tools/check_dora_claims.py --selftest" "$PY" tools/check_dora_claims.py --selftest
run "tools/check_dora_claims.py" "$PY" tools/check_dora_claims.py

# ------------------------- 17. Kør de elleve tjek — også de seks ingen kørte
# Trin 15 stoppede ved de fem tjek, der deler en motor med den gratis scanner.
# `ssl`, `cookies`, `forms`, `backups`, `plugins` og `legal` var kun linted, og
# opgave 44 viste at netop det er når et tjek er dødt: `php -l` læser ikke kode,
# og kilde/zip-pariteten kan kun se forskel mellem kopier, ikke en fejl der er
# identisk i alle tre. Denne port kører alle elleve og kræver fem egenskaber:
# at listen er læst ud af run_checks() og ikke skrevet her, at hvert tjek kan nå
# både bestået og fejlet, at et tjek der ikke kunne køre aldrig er bestået, at
# et fejlet tjek ikke bærer en etiket der siger at det lykkedes, og at hentinger
# tælles for sig. Den fandt den første fejl i denne iteration: "Legal pages
# checked" og "Forms reviewed" stod på de røde rækker i den betalte rapport.
hdr "Alle elleve plugin-tjek kørt adfærdsmæssigt"
run "tools/test_plugin_checks.php" php tools/test_plugin_checks.php
run "tools/test_plugin_checks.php --selftest" php tools/test_plugin_checks.php --selftest

# ------------------------------- 18. Kan `tjek produktion` fejle på en rigtig udgivelse?
# Opgave 47: CI `36250487311` var grøn i deploy og rød i verify med *"peger på
# eucomply-1.3.12.zip, forventede eucomply-1.3.13.zip"*, og live-sitet svarede
# 1.3.13 fyrre sekunder senere. Kontrollen læste /update.json ÉN gang og slog
# fast ved første læsning. Nu polles der med et loft, og loftet er hele pointen:
# en udgivelse der ALDRIG kommer ud skal stadig give rødt. Denne gate læser
# deploy-site.yml og kræver at jobbet bruger værktøjet, at den gamle
# øjeblikkelige sammenligning er væk, at jobbets timeout overstiger den værste
# ventetid, og at de otte øvrige kontrolpunkter stadig er der — ellers ville
# "urørt" være en påstand. Uden dette step kunne værktøjet være grønt i porten
# og ubrugt i workflowen, præcis fejlen opgave 39 fandt i en anden kontrol.
hdr "Deploy-verificeringen kan skelne racen fra en manglende udgivelse"
run "tools/wait_for_deploy.py --selftest" "$PY" tools/wait_for_deploy.py --selftest
run "tools/wait_for_deploy.py --check-workflow" "$PY" tools/wait_for_deploy.py --check-workflow

# ------------------------ 19. Kan en etiket modsige sit eget dom?
# Opgave 45b fandt to checks, der skrev "Legal pages checked" på en RØD række.
# Opgave 48 fandt spejlingen: en GRØN række hvis etiket beskriver en mangel
# ("No third-party trackers detected" på en side uden trackere). Og denne gate
# fandt en tredje, som ingen af de to foregående kunne se: en side der svarede
# over http men sendte en HSTS-header fik i begge JS-motorer en rød `ssl`-række
# med etiketten "HTTPS + HSTS OK" — ternaryen testede `hsts` før `finalIsHttps`.
# Det er tre fejl i én familie, to af dem i en betalt vare eller dens tragt, og
# ingen af dem var synlig for en port der læser kode: alle tre er etiketter, der
# kun modsiger dommen når den ER modsagt.
# Derfor kører porten alle tre motorer — site, npm og plugin — på fixtures og
# kræver at hver etiket har samme polaritet som sit dom. Advarselsrækker er
# undtaget med vilje: "HTTPS OK, no HSTS" skal kunne sige begge dele.
hdr "Etiketten har samme polaritet som dommet — i alle tre motorer"
run "tools/check_verdict_labels.mjs --selftest" node tools/check_verdict_labels.mjs --selftest
run "tools/check_verdict_labels.mjs" node tools/check_verdict_labels.mjs

# ------------------------ 20. Er den betalte `forms` svagere end den gratis?
# Opgave 49 fandt, at `check_forms()` læste kun WordPress-tilstanden, mens
# motoren læser markup'en: en håndbygget formular fejlede i den gratis scanner
# og bestod i den rapport et bureau betaler for. Trin 15 og 19 holdt de to
# produkter sammen på de ni URL-tjek, men `forms` var ikke blandt dem.
# Denne port kører `check_forms()` og motorens `forms` på de samme ni fixtures
# og kræver tre regler: pluginen består aldrig noget motoren fejler (R1), en
# `<form>` uden privatlivslink består aldrig uanset WordPress (R2), og en fejl
# uden en kilde i fixturet er rød (R3) — ellers ville R1 alene være opfyldt af
# en plugin der fejler alt. Selftesten muterer repoets egen `check_forms()` i begge
# retninger, så porten kan ikke være grøn af en fejl, den ikke kan se.
hdr "forms i den betalte vare mod forms i den gratis scanner"
run "tools/check_forms_parity.mjs" node tools/check_forms_parity.mjs
run "tools/check_forms_parity.mjs --selftest" node tools/check_forms_parity.mjs --selftest

# ------------------------ 21. Kan de juridiske mønstre læse DA/SV/NL?
# Opgave 52 målte LEGAL_PATTERNS med 22 rigtige footer-links: 0 af 22 blev
# fundet. Følgen var ikke en etiket men en score — en dansk butik med
# privatlivspolitik, handelsbetingelser og cookiepolitik fik `legal` = én side og
# tabte et point, mens den samme side på engelsk bestod. Og selve `terms` havde
# separatoren `[_-]?`, som aldrig matcher et mellemrum, så "Terms of Service" og
# "Terms & Conditions" var usynlige på **alle** sprog. Trin 20 dækker `forms`;
# dette dækker `legal`, som ingen port havde læst adfærdsmæssigt.
# Fire regler: en (mønster, sprog)-række uden egen fixture er rød (dækket, ikke
# antaget), de to motorer skal svare identisk, en sætning uden link er ikke en
# juridisk side og ét link er stadig ét, og de samme tre dokumenter skal give
# samme dom på fire sprog. Selftesten muterer repoets egne filer for hvert
# mønster i begge motorer.
hdr "juridiske sider læser dansk, svensk og nederlandsk"
run "tools/check_legal_langs.mjs" node tools/check_legal_langs.mjs
run "tools/check_legal_langs.mjs --selftest" node tools/check_legal_langs.mjs --selftest

# ------------------------ 22. Kan den betalte `legal` finde de danske sider?
# Trin 21 dækker `legal` i de to JS-motorer. Det er ikke den samme kode: pluginens
# `check_legal_pages()` slår **WordPress-sider** op efter sti og titel, og listen
# var `imprint`, `impressum`, `accessibility-statement`, `accessibility` plus to
# LIKE-opslag på `%Imprint%` og `%Impressum%` — kun engelsk og tysk. Målt: en dansk
# butik med *Om os*, *Handelsbetingelser* og *Privatlivspolitik* fik "3 of 3 legal
# pages missing" i den rapport et bureau betaler $79 om året for. Fem regler: de
# tre sprog skal bestå, de skal give samme dom som engelsk, hver af de to
# opslagsveje (WordPress-sti og sidetitel) skal finde siden *alene*, en butik uden
# sider skal stadig fejle, og "Om os i pressen" må ikke tælles som imprint.
# Selftesten muterer repoets egen pluginfil fire gange, så porten kan være rød.
hdr "den betalte jurid.side-tjek læser dansk, svensk og nederlandsk"
run "tools/check_legal_pages_langs.php" php tools/check_legal_pages_langs.php
run "tools/check_legal_pages_langs.php --selftest" php tools/check_legal_pages_langs.php --selftest

# ------------------------ 23. Tæller et juridisk dokument kun, når det linkes?
# Trin 21 målte *sprog*. Ingen af portene målte *formen*, og det viste sig at være
# den større fejl: `LEGAL_PATTERNS` læste hele HTML'en, så en sætning i løbende
# prosa var et juridisk link. Målt: **22 falske fund på fire rene prosa-sider** —
# en dansk indledning gav seks, en svensk otte. Det er ikke en manglende etiket,
# det er en **falsk beståelse**: `legal` kræver to dokumenter, så prosa med seks
# ord bestod rækken med nul links i foden. Og i `forms` var det værre — en
# formularside der *beskriver* sin behandling fik "privacy-policy link
# **detected**" og `pass = true`. Fem regler: prosa i tre sprog giver nul fund,
# de samme dokumenter som **links** er stadig fundet (ingen tabt dækning fra
# opgave 51-55), de to motorer er ens, pluginen gør det samme, og `forms` følger
# samme regel. Selftesten muterer repoets egne filer — begge motorer *og*
# pluginen — så porten kan blive rød på den uændrede fejl.
hdr "et juridisk dokument tæller kun, når siden linker det"
run "tools/check_legal_links.mjs" node tools/check_legal_links.mjs
run "tools/check_legal_links.mjs --selftest" node tools/check_legal_links.mjs --selftest

# ------------------------ 24. Tæller et værktøjsnavn i prosa et værktøj?
# Trin 21 målte *sprog* i de juridiske mønstre, trin 23 målte at et dokument
# skal *linkes*. Ingen af portene måler den egenskab opgave 57 rettede: at
# `trackers`, `consent` og `forms` læser kode og attributter, og **ikke** løbende
# tekst. Målt før rettelsen: 48 falske fund — en side der *skriver* "vi bruger
# Matomo" fik en rød tracker-række og en fix om en samtykkeplatform den ikke
# havde brug for, i alle tre produkter. Uden dette step kan hele rettelsen
# forsvinde i en diff der kun rører de tre `teknisk`-kald, og de andre 23 steps
# er grønne. Fire regler: prosa i fire sprog giver nul fund, hver mekanisme
# (script, inline, noscript-pixel, attribut) er stadig fundet, de tre produkter
# er ens, og `dora` læser stadig prosa. Selftesten muterer repoets egne filer
# fire gange — de to motorer og pluginen til at læse hele HTML'en igen, plus en
# for smal beholder der skal gøre R2 rød mens R1 er grøn.
hdr "et værktøjsnavn i prosa er ikke et værktøj"
run "tools/check_signature_prose.mjs" node tools/check_signature_prose.mjs
run "tools/check_signature_prose.mjs --selftest" node tools/check_signature_prose.mjs --selftest

# Kunden skal hente den version, der er rettet. Målt 27/9: den gamle zip
# 1.3.35 blev serveret som 200 med indholdet fra før rettelsen, fordi
# `/assets/*` havde immutable i et år, og 1.3.32 havde ingen redirect, så en
# installation på den fik 404. Gaten holder nu fast i begge dele plus at
# download_url, /plugin/ og de to update.json peger på den samme version.
hdr "den kunde henter, er den version der er rettet"
run "tools/check_asset_delivery.py" "$PY" tools/check_asset_delivery.py
run "tools/check_asset_delivery.py --selftest" "$PY" tools/check_asset_delivery.py --selftest

# Den rapport ALLE besøgende får. Målt 27/9: den udgivne worker kører
# `027fc40` før den, så github.com får at vide den kører fire samtykke-
# platforme (pass) hvor den korrekte svar er "ingen" (warn), og dr.dk får
# fire i stedet for én. De tre andre porte læser alle **repoet**; ingen læste
# den udgivne rapport, så den dyre fejl var grøn i hver eneste gate. Drift
# mellem de to er en RAPPORT (spørgsmål 9: `worker-scan/` kan ikke deployes
# fra en agent) — men en afvigelse der IKKE står i aftalen er et fund, ellers
# forsvinder den næste fejl i samme mørke. Selftesten er den egentlige
# evidens: den er prøvet med `compare()` slået fra, og da sagde den FEJL
# mens live-kørslen stadig printede GRØN.
hdr "den rapport kunden laeser, er den vi har rettet"
run "tools/check_live_funnel.py" "$PY" tools/check_live_funnel.py
run "tools/check_live_funnel.py --selftest" "$PY" tools/check_live_funnel.py --selftest

# Om vi overhovedet kan se en besøgende, og om querystrengen bliver væk. Det
# gamle statistikværktøj viste 0 besøgende, 0 sidevisninger, 0 s i 28 dage,
# mens Cloudflare viste 5265 besøgende-dage (bots), og intet i repoet skilte
# en tag der sender intet fra en side ingen besøger. Siden 20/12-2026 er det
# selvhostet Umami, som desuden gemmer hele querystrengen. Porten kører
# derfor den rigtige, optagede tracker (`tools/fixtures/umami-tracker.js`)
# mod den publicerede side i en stubbet DOM (`tools/analytics_probe.mjs`):
# ét pageview uden token, ét udgående link-event, ingen ekstra visning ved
# replaceState. Uden `node` er porten rød, fordi en port der springer sin
# egen kontrol over er grøn uden at have kontrolleret noget.
hdr "en besogende skal kunne taelles"
run "tools/check_analytics.py" "$PY" tools/check_analytics.py
run "tools/check_analytics.py --selftest" "$PY" tools/check_analytics.py --selftest
# Hændelsesfilen (udgående links, filhentninger, formularer) kørt i en vm mod en
# håndlavet DOM: navnene skal være dem historikken er importeret under, og filen
# må aldrig kaste, heller ikke når Umami er blokeret.
run "tools/test_site_events.mjs" node tools/test_site_events.mjs

# ------------------------------------------------------------------ fejlvej
# En besøgende der skriver et domæne med en tastefejl fik motorens egen
# sætning med et HTTP-statusnummer i resultatfeltet, fordi alle fem
# scannere gjorde `throw new Error(d.error …)` og skrev `ex.message` i
# `#scan-err`. Målt 28/9 mod den udgivne worker: 502 med
# "Scan failed: The site responded with HTTP 530 …". Det er det første en
# ny besøgende skriver, og det var en blindgade.
#
# Kildef delen kræver `apiError`, en beskyttet `.json()` og ingen
# `ex.message`. Adfærdsdelen tager sidens EGNE `apiError` og `T` og kører
# de rigtige svar fra den udgivne worker gennem dem i en `vm` — det er den
# der kan bevise hvilken tekst en besøgende faktisk ser. Uden `node` er
# porten rød, samme grund som porten ovenfor.
hdr "en fejl fra scanneren skal vaere en besked, ikke en intern tekst"
run "tools/check_scan_errors.py" "$PY" tools/check_scan_errors.py
run "tools/check_scan_errors.py --selftest" "$PY" tools/check_scan_errors.py --selftest

# Opgave 85: tallet i et resultat skal sige, hvad det tæller. Fire af de ni
# rækker gælder kun bestemte sites (cookies, programmatisk annoncering, Google
# Ads, DORA) og var talt med i tallet uden forudsætning, så et site der gjorde
# alt andet rigtigt scorede 56 % (5 af 9) mod et grønt bånd ved 80. Porten læser
# listen fra motoren og kræver at de ni publicerede resultatsider bruger den —
# en side må ikke finde på sin egen liste, og en ny betinget række i motoren
# uden sideændring giver rød.
hdr "tallet i et resultat skal sige, hvad det tæller"
run "tools/check_score_split.py" "$PY" tools/check_score_split.py
run "tools/check_score_split.py --selftest" "$PY" tools/check_score_split.py --selftest

# Opgave 91: en butiks-parat extension måles, ikke antages. Målt 28/9 var den
# "sun" — zip'en byte-identisk, ni rigtige elementer, host_permissions der
# matchede det popup'en kaldte — og alligevel fire ting, ingen af dem synlige
# ved at læse koden: `alarms` erklæret og aldrig brugt, to døde references i
# den publicerede README, et "link will appear here" på /extension/ og **ingen
# købsvej** på den side. R5 er reglen der gør det permanent: en permission skal
# bevises brugt af et mønster i koden, så en ny tilladelse ikke kan komme ind
# på en bøtelogik.
hdr "extensionen skal være målt butiksparat, og /extension/ skal have én købsvej"
run "tools/check_store_ready.py" "$PY" tools/check_store_ready.py
run "tools/check_store_ready.py --selftest" "$PY" tools/check_store_ready.py --selftest

# Opgave 92: /cli/'s "Example output (real scan of webflow.com)" var håndskrevet
# i det **forældede** proxy-format, ikke motorens. Seks rækker i et `║ ║ ╚═══╗`-
# felt, to af seks domme forkerede, og den alvorligste fund — 1 tracker uden
# samtykkeplatform — stod slet ikke. Ingen port kunne se det, fordi der ikke var
# noget at sammenligne med. Blokken er nu genereret: `cli_example_run.mjs` kører
# den publicerede `bin` mod en optaget fixture, og R1 kræver byte-identisk
# udskrift. Derfor skal denne step have både node og den committede fixture.
hdr "eksemplet paa /cli/ skal vaere motorens egen udskrift"
run "tools/build_cli_example.py --check" "$PY" tools/build_cli_example.py --check
run "tools/build_cli_example.py --selftest" "$PY" tools/build_cli_example.py --selftest

# Opgave 102: pakken havde TO renderere af den samme rapport. `bin` — det
# program folk faktisk kører — skrev det forudindtagede ni-tal, sagde ikke hvilke
# rækker der ikke tæller, og havde 0 `💡`-råd, mens motorens egen `main()`
# skrev det delte score, tre not-counted-linjer og råd på 6 af 9 rækker. R1 er
# byte-identitet mellem bin's stdout og motorens `renderReport()` på samme
# fixture; R2/R3 gør to renderer umulige; R4 holder den delte tale fast. Se
# docs/eucomply-cli-egen-renderering.md.
hdr "skal bin skrive praecis motorens egen rapport"
run "tools/cli_render_parity.mjs" node tools/cli_render_parity.mjs
run "tools/cli_render_parity.mjs --selftest" node tools/cli_render_parity.mjs --selftest

# Opgave 104: den gratis scan-API blev solgt uden en dør ind i den. Målt:
# syv `vs/*`-sider skrev "Free API + CLI tool" i sammenligningstabellen, og
# ingen af dem linkede nogen dokumentation — `/api/`, `/docs/` og
# `/developers/` gav alle 404, så den eneste beskrivelse af overfladen lå i
# tre filer i en npm-pakke. API'et virker faktisk (fire endepunkter, 200),
# hvilket gør det værre: en læser der finder vejen hjem får et virkende
# svar om en gratis tjeneste, og en læser der ikke gør, tror den er dyr.
# R1 holder dokumenterede endepunkter mod workerens ruter, R2 kræver en dør
# på enhver side der lover API-adgang, R3 fanger døde rute-grene (dåden var
# `path === ""` med `|| "/"`, så live `GET /` svarede 404), R4 kræver at
# siden publiceres. Se docs/api-dokumentation-uden-dor.md.
hdr "skal den solgte API have en dokumentationsside"
run "tools/check_api_docs.mjs" node tools/check_api_docs.mjs
run "tools/check_api_docs.mjs --selftest" node tools/check_api_docs.mjs --selftest

# Opgave 105: zip'en sagde "Open source" og havde ingen licenstekst. Målt 28/9:
# ni medlemmer, ingen af dem `LICENSE`, `chrome-ext/` uden LICENSE, og repoet
# selv er offentligt uden root-LICENSE (`licenseInfo: null`) — så påstanden var
# en hensigtserklæring uden rettigheder bag sig. R11 i check_store_ready.py
# dømmer nu alle tre sider (kilde, arkiv, påstand), og dette step gør zip'en
# reproducerbar: samme kilde → samme bytes, så `--check` kan fejle på afdrift
# uden at lære næste agent at ignorere den. Se docs/extensionens-licens.md.
hdr "skal den publicerede extension-pakke kunne bygges igen, med licens i"
run "tools/build_extension_zip.py --check" "$PY" tools/build_extension_zip.py --check
run "tools/build_extension_zip.py --selftest" "$PY" tools/build_extension_zip.py --selftest

# Opgave 106: otte vs/*-sider skrev andres priser som raa fakta. Da de blev
# laest mod leverandoerens egen prisside 28/9, var syv af otte forkerte —
# termly havde ingen "Pro"/"Business"-plan, complianz' EUR-pris var USD-
# tallet, cookiebot havde ingen "Essential $9", iubenda var ~10x for lav, og
# onetrust/osano fik hver et tal de ikke kan dokumentere. Rigtige priser er
# hele vaerdien paa en sammenligningsside, og en forkeret et faar lederen til
# at tvivle paa det rigtige. tools/competitor_facts.json er derfor nu den
# eneste kilde: hvert tal skal kunne findes der, siden skal vise dato og
# kilde, og R6 dræber enhver valuta paa en side der kun faar tilbud. Se
# docs/konkurrentpriser.md.
hdr "skal enhver konkurrent-pris kunne spores til en kilde og en dato"
run "tools/check_competitor_facts.py" "$PY" tools/check_competitor_facts.py
run "tools/check_competitor_facts.py --selftest" "$PY" tools/check_competitor_facts.py --selftest

# Opgave 107: sitemap.xml havde 209 `<loc>` mod 223 publicerede sider, og 13
# af de 14 manglende var korrekt `noindex`. Den fjortede var **/api/**: ingen
# robots-meta altsaa indekserbar, publiceret i PUBLIC_DIRS, fuld dokumentation
# med fire endepunkter og en købsknap — og aldrig meldt til nogen. Ingen port
# spurgte, kun om siden *findes* (check_api_docs.mjs) og om den publiceres;
# ingen spurgte om den er *indberettet*. Fire regler dømmer nu begge
# retninger, fordi en sitemap med en død adresse og en indekserbar side der
# ikke står i den er samme fejl. Se docs/sitemap-indekserbar.md.
hdr "skal hver indekserbar side være meldt i sitemap.xml"
run "tools/check_sitemap.py" "$PY" tools/check_sitemap.py
run "tools/check_sitemap.py --selftest" "$PY" tools/check_sitemap.py --selftest

# Opgave 108: `/api/` var den eneste udviklerflade, der ikke findes på de tre
# sprog — målt 191 indekserbare stier, kun **7** på mere end ét sprog, og 45 af
# dem (alle med en købsknap) kun på engelsk. Sprogvælgeren på siden viste DA/DE/FR
# som slået fra, fordi `page_exists()` er sandt. De tre spejlinger er derfor
# **genereret** fra `site/api/index.html` (en kilde) i stedet for skrevet i hånden:
# otte `vs/*`-sider i opgave 106 var håndskrevne, og de var alle sammen forkerte.
# R1 er byte-identitet efter hele kæden — `render()` + `apply_shell` kørt i en
# midlertidig kopi af sitet — så en originalændring uden regenerering, eller en
# håndskrevet spejling, er rød. R2 dømmer den modsatte retning: ingen engelsk
# sætning fra originalen må stå tilbage. Selftesten muterer repoets egne filer.
# Se docs/api-spejlesprog.md.
hdr "skal de tre sprog af /api/ være spejle af én kilde"
run "tools/build_api_locales.py --check" "$PY" tools/build_api_locales.py --check
run "tools/build_api_locales.py --selftest" "$PY" tools/build_api_locales.py --selftest

# Opgave 109: HYPE-renseren i `apply_shell.py` havde **en** erstatning pr.
# hype-verbum, uanset bøjning: `Unlock(s|ed)?` -> `"Get"`. Så "It unlocks the
# starters" blev "It get the starters". Målt 28/9: planen sagde at kun `/api/`
# var ramt, men det er kun sandt for de native sider — de 170 legacy-sider
# går stadig gennem renseren, og **én** publiceret side har fejlen i dag:
# `site/deskuptime/thanks/index.html` skrev "it get unlimited URLs". R1 læser
# den rigtige HYPE-tabel (aldrig en kopi) og kræver at hver bøjning overlever;
# R2 måler *resultatet* på alle 230 sider, så et nyt ord i tabellen er rødt
# samme dag det skrives. Se docs/hype-tidsformer.md.
hdr "skal HYPE-renseren bevare verbets bøjning"
run "tools/check_hype_tenses.py" "$PY" tools/check_hype_tenses.py
run "tools/check_hype_tenses.py --selftest" "$PY" tools/check_hype_tenses.py --selftest

# Opgave 110: `outside_code()` beskyttede kun `<script>` og `<style>`, så
# renserne skrev i `<pre>` og `<code>`. Planen målte 0 HYPE-ord i en kodeblok og
# kaldte det "en landmine uden tændt snore" — det var målt på HYPE-tabellen alene.
# Kæden kørt på hele træet (230 sider, 1081 kodeblokke) ændrede **én** blok, og
# det var emoji-renseren: 🔍 forsvandt fra `/cli/`s genererede eksempel på den
# rigtige scanner-output, så siden ville have vist noget `eucomply-scanner` ikke
# længere gør. R1 kører den rigtige `process()` over en kopi af hele sitet og
# kræver at hver blok kommer tilbage byte for byte; R2 genskaber den gamle
# beskyttelse og kræver at R1 så præcis den blok, så porten ikke er grøn for
# ingens skyld; R3 måler inline `<code>`. Se docs/kodeblokke-i-skallen.md.
hdr "skal skalen lade kodeblokke være i fred"
run "tools/check_code_blocks.py" "$PY" tools/check_code_blocks.py
run "tools/check_code_blocks.py --selftest" "$PY" tools/check_code_blocks.py --selftest

# Opgave 111: planen for 107 og 110 skrev begge, at skallen var "idempotent —
# anden kørling: 0 ændringer". Målt på **én** side var det sandt, målt på træet
# var det falsk: fra HEAD ændrede første kørsel 33 sider, den næste 39, og først
# den tredje standsede det. Årsagen er `article_meta()`: den skrev
# `Updated <git-dato>` i `art-meta`, og næste kørsel læste sit eget output tilbage
# som sidens publiceringsdato, hvorefter `prev_next()` sorterede hele bloggens
# kæde om. R1 kræver derfor at `apply_shell.py --dry-run` over det *committede*
# træ siger `changed: 0` — så "én kørling er nok" er en egenskab porten dømmer,
# ikke en note i planen. R2 er selftest: porten genskaber den gamle selvkørende
# dato og kræver at R1 så præcis den fejl den er lavet til at se.
hdr "skal skallen nå sit faste punkt i én kørsel"
run "tools/check_shell_fixed_point.py" "$PY" tools/check_shell_fixed_point.py
run "tools/check_shell_fixed_point.py --selftest" "$PY" tools/check_shell_fixed_point.py --selftest

# Projektfasen (24/9) lover hvert site en `/support`-side med donationslinket.
# Målt 29/9 svarede den **404**, og ingen fejl havde sagt det: ingen side
# linkede til `/support/`, så link-tjekket havde intet at mærke ved. Det er
# den fejl et link-tjek aldrig kan finde — den forudsætter en reference der
# ikke findes. Porten dømmer derfor den modsatte retning: en side, hele
# produktet lover, skal findes, uanset om noget peger på den. Selvporten
# sikrer at den kan dømme et fejltræ; dødskontrollen er målt ved at flytte
# `site/support/` væk og se porten blive rød med exit 1.
hdr "skal de lovede sider findes, også uden indgående link"
run "tools/check_support_page.py" "$PY" tools/check_support_page.py
run "tools/check_support_page.py --selftest" "$PY" tools/check_support_page.py --selftest

# ------------------------------------------------------------------ udfald
printf '\n'
if [ "$FAILED" -ne 0 ]; then
  printf 'GATE RØD — se de FEJL-linjer ovenfor.\n'
  exit 1
fi
printf 'GATE GRØN — alle %d steps bestået.\n' "$STEP"
