// Adfærdsdom over `site/assets/site-events.js`: de tre hændelser den sender til
// selvhostet Umami, og at den aldrig kan vælte siden.
//
// Filen køres i en vm mod en håndlavet DOM, som en browser ville se den:
//   - klik på et link til en anden vært    -> "Outbound Link: Click" {url}
//   - klik på et link til en fil (.zip …)  -> "File Download" {url} uden query
//   - en gyldig formular der sendes        -> "Form: Submission"
// Navne og prop-nøgler er de samme som den tidligere statistik brugte, fordi historikken er
// importeret under de navne.
//
// Umami har ingen kø før scriptet er hentet. Derfor dømmes også, at et kald der
// kommer før `window.umami` findes bliver sendt, når den dukker op inden for 15
// sekunder, og at det opgives bagefter uden at kaste.
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import vm from 'node:vm';

const root = fileURLToPath(new URL('..', import.meta.url));
const kilde = readFileSync(root + 'site/assets/site-events.js', 'utf8');

let pass = 0, fail = 0;
const ok = (navn, cond, info = '') => { if (cond) pass++; else { fail++; console.log('FEJL:', navn, info); } };

// En lille verden: dokument med lyttere, falsk ur og falsk setTimeout, så de 15
// sekunder kan spoles uden at vente.
function verden({ umami = true, kaster = false, host = 'eucomplypro.com', pathname = '/', search = '', links = [] } = {}) {
  const lyttere = {};
  const kald = [];
  const timere = [];
  let nu = 1000;
  const win = {
    umami: umami ? { track: (...a) => { if (kaster) throw new Error('boom'); kald.push(a); } } : undefined,
  };
  const ctx = {
    window: win,
    location: { host, pathname, search },
    URL, URLSearchParams,
    document: {
      querySelectorAll: () => links, addEventListener: (type, fn, capture) => { (lyttere[type] ||= []).push({ fn, capture }); } },
    Date: { now: () => nu },
    setTimeout: (fn, ms) => { timere.push({ fn, ms }); return timere.length; },
  };
  // Enhver berøring af browserens lager noteres. Lageret har en gammel kampagne,
  // så en læsning også ville kunne ses på linket.
  const roert = [];
  const lager = { getItem: () => '{"utm_source":"gemt"}', setItem: () => {} };
  for (const obj of [ctx, win]) for (const navn of ['sessionStorage', 'localStorage']) {
    Object.defineProperty(obj, navn, { get: () => { roert.push(navn); return lager; } });
  }
  Object.defineProperty(ctx.document, 'cookie', { get: () => { roert.push('cookie'); return ''; }, set: () => { roert.push('cookie'); } });
  vm.createContext(ctx);
  vm.runInContext(kilde, ctx);
  return {
    kald, lyttere, win, roert, location: ctx.location,
    send: (type, event) => (lyttere[type] || []).forEach((l) => l.fn(event)),
    spol: (ms) => { nu += ms; const k = timere.splice(0); k.forEach((t) => t.fn()); return k.length; },
  };
}

const link = (href, host) => ({ tagName: 'A', href, host, parentNode: null });
const klik = (a, extra = {}) => ({ type: 'click', button: 0, target: a, ...extra });

// 1. Lyttere: samme tre som den tidligere statistikkode, og i capture-fasen.
{
  const v = verden();
  ok('klik, auxclick og submit lyttes på, alle i capture-fasen',
    ['click', 'auxclick', 'submit'].every((t) => v.lyttere[t]?.length === 1 && v.lyttere[t][0].capture === true),
    JSON.stringify(Object.keys(v.lyttere)));
}

// 2. Udgående link.
{
  const v = verden();
  v.send('click', klik(link('https://github.com/mahope/x?a=1', 'github.com')));
  ok('udgående link sender "Outbound Link: Click" med hele href',
    JSON.stringify(v.kald) === JSON.stringify([['Outbound Link: Click', { url: 'https://github.com/mahope/x?a=1' }]]),
    JSON.stringify(v.kald));
}

// 3. Link inde i et element: det er ankeret der dømmes, ikke det man ramte.
{
  const v = verden();
  const a = link('https://example.org/', 'example.org');
  v.send('click', klik({ tagName: 'SPAN', parentNode: { tagName: 'B', parentNode: a } }));
  ok('klik på barn af et udgående link tæller', v.kald.length === 1 && v.kald[0][0] === 'Outbound Link: Click', JSON.stringify(v.kald));
}

// 4. Samme vært: intet, medmindre det er en fil.
{
  const v = verden();
  v.send('click', klik(link('https://eucomplypro.com/blog/', 'eucomplypro.com')));
  v.send('click', klik({ tagName: 'A', href: 'mailto:a@b.dk', host: '', parentNode: null }));
  ok('link på egen vært og mailto sender ingenting', v.kald.length === 0, JSON.stringify(v.kald));
}

// 5. Filhentning: query fjernes, endelsen skal være på listen.
{
  const v = verden();
  v.send('click', klik(link('https://eucomplypro.com/downloads/x.zip?v=2', 'eucomplypro.com')));
  v.send('click', klik(link('https://eucomplypro.com/downloads/readme.html', 'eucomplypro.com')));
  ok('.zip på egen vært sender "File Download" uden query, .html sender intet',
    JSON.stringify(v.kald) === JSON.stringify([['File Download', { url: 'https://eucomplypro.com/downloads/x.zip' }]]),
    JSON.stringify(v.kald));
}

// 6. Udgående hentning tæller kun som udgående (som i den gamle kode).
{
  const v = verden();
  v.send('click', klik(link('https://cdn.example.org/a.pdf', 'cdn.example.org')));
  ok('en pdf på en anden vært er ét udgående klik, ikke to', v.kald.length === 1 && v.kald[0][0] === 'Outbound Link: Click', JSON.stringify(v.kald));
}

// 7. Midterklik tæller, højreklik gør ikke.
{
  const v = verden();
  v.send('auxclick', klik(link('https://example.org/', 'example.org'), { type: 'auxclick', button: 2 }));
  ok('højreklik tæller ikke', v.kald.length === 0, JSON.stringify(v.kald));
  v.send('auxclick', klik(link('https://example.org/', 'example.org'), { type: 'auxclick', button: 1 }));
  ok('midterklik tæller', v.kald.length === 1, JSON.stringify(v.kald));
}

// 8. Formularer: kun gyldige (eller novalidate) tæller.
{
  const v = verden();
  const form = (gyldig, novalidate) => ({ target: { hasAttribute: (n) => n === 'novalidate' && novalidate, checkValidity: () => gyldig } });
  v.send('submit', form(false, false));
  ok('en ugyldig formular sender ingenting', v.kald.length === 0, JSON.stringify(v.kald));
  v.send('submit', form(true, false));
  v.send('submit', form(false, true));
  ok('en gyldig og en novalidate-formular sender "Form: Submission" uden props',
    JSON.stringify(v.kald) === JSON.stringify([['Form: Submission'], ['Form: Submission']]), JSON.stringify(v.kald));
}

// 9. Umami er der ikke endnu: prøv igen, send når den dukker op.
{
  const v = verden({ umami: false });
  v.send('click', klik(link('https://example.org/', 'example.org')));
  ok('før umami findes, sættes en ny prøve i gang i stedet for at miste hændelsen', v.spol(500) === 1 && v.kald.length === 0);
  v.win.umami = { track: (...a) => v.kald.push(a) };
  v.spol(500);
  ok('når umami dukker op, sendes hændelsen præcis én gang',
    JSON.stringify(v.kald) === JSON.stringify([['Outbound Link: Click', { url: 'https://example.org/' }]]), JSON.stringify(v.kald));
}

// 10. Umami kommer aldrig: opgiv efter 15 sekunder, uden at kaste.
{
  const v = verden({ umami: false });
  v.send('click', klik(link('https://example.org/', 'example.org')));
  let runder = 0;
  for (; runder < 100 && v.spol(500) > 0; runder++);
  ok('prøverne holder op efter ca. 15 sekunder', runder >= 28 && runder <= 32, 'runder: ' + runder);
}

// 11. En tracker der kaster, eller en klik-hændelse uden mål, vælter aldrig siden.
{
  const v = verden({ kaster: true });
  let kastede = false;
  try {
    v.send('click', klik(link('https://example.org/', 'example.org')));
    v.send('click', { type: 'click', button: 0, target: null });
    v.send('submit', { target: null });
  } catch { kastede = true; }
  ok('ingen undtagelse når tracker.track kaster eller målet mangler', !kastede);
}

// 12. Købslinks: kilden følger med til Stripe, og klikket giver checkout-klik.
const PRO = 'https://buy.stripe.com/eVq00i4YH6UG69g0ObbMQ03';
const koeb = (href = PRO) => link(href, 'buy.stripe.com');
{
  const a = koeb();
  const foerste = verden({ pathname: '/da/pricing/', search: '?utm_source=news%20letter&utm_campaign=jul&token=hemmelig', links: [a] });
  const u = new URL(a.href);
  ok('linket mærkes ved indlæsning med side og kilde i client_reference_id',
    u.searchParams.get('client_reference_id') === 'eucomply_da-pricing_news-letter', a.href);
  ok('utm sendes videre, andre parametre gør ikke',
    u.searchParams.get('utm_source') === 'news letter' && u.searchParams.get('utm_campaign') === 'jul' && !a.href.includes('hemmelig'), a.href);

  foerste.send('click', klik(a));
  ok('klik sender udgående link uden query og checkout-klik med produkt og kilde',
    JSON.stringify(foerste.kald) === JSON.stringify([['Outbound Link: Click', { url: PRO }],
      ['checkout-klik', { produkt: 'eucomply-pro', kilde: 'news-letter' }]]), JSON.stringify(foerste.kald));
  ok('et klik mærker ikke linket to gange', a.href.match(/client_reference_id/g).length === 1, a.href);
  ok('intet lager eller cookie røres med kampagne', foerste.roert.length === 0, JSON.stringify(foerste.roert));

  // Næste side har ingen utm i adressen: intet huskes.
  const b = koeb();
  const v = verden({ pathname: '/pro/', links: [b] });
  v.send('click', klik(b));
  ok('uden utm i adressen er næste side direct',
    b.href === PRO + '?client_reference_id=eucomply_pro_direct' && v.kald[1][1].kilde === 'direct' && v.roert.length === 0, b.href);
}
{
  const a = koeb();
  const v = verden({ search: '?utm_source=foer', links: [a] });
  v.location.search = '?utm_campaign=nu';
  v.send('click', klik(a));
  ok('klikket læser adressen igen og lader ikke gamle utm blive hængende',
    a.href === PRO + '?client_reference_id=eucomply_home_direct&utm_campaign=nu', a.href);
}
{
  const a = koeb();
  const v = verden();
  v.send('click', klik(a));
  ok('et sent tilføjet link uden utm mærkes ved klik som home/direct',
    new URL(a.href).searchParams.get('client_reference_id') === 'eucomply_home_direct' && !a.href.includes('utm_'), a.href);
  ok('kilden er direct', v.kald[1]?.[1]?.kilde === 'direct', JSON.stringify(v.kald));
}
{
  const a = koeb();
  verden({ pathname: '/' + 'æ/b'.repeat(200), search: '?utm_source=' + 'x'.repeat(500), links: [a] });
  const id = new URL(a.href).searchParams.get('client_reference_id');
  const b = koeb();
  verden({ pathname: '/pro/', search: '?utm_source=' + encodeURIComponent('новости'), links: [b] });
  ok('en kilde helt uden tilladte tegn er other, ikke direct',
    new URL(b.href).searchParams.get('client_reference_id') === 'eucomply_pro_other', b.href);
  ok('client_reference_id holder Stripes format', /^[A-Za-z0-9_-]{1,200}$/.test(id), id);
}
{
  const d = link('https://donate.stripe.com/7sYeVcbn50wieFM8gDbMQ0c', 'donate.stripe.com');
  const v = verden();
  v.send('click', klik(d));
  ok('donation er ikke et køb', v.kald.length === 1 && !d.href.includes('?'), JSON.stringify(v.kald));
}
// Produktkortet i filen skal passe med kontrakten, for hvert link der er i salg.
{
  const { products } = JSON.parse(readFileSync(root + 'tools/stripe_products.json', 'utf8'));
  for (const p of products) {
    if (!p.url.startsWith('https://buy.stripe.com/') || !kilde.includes(p.url.split('/').pop())) {
      ok(`${p.product_key} mangler i PRODUCTS`, p.scope === 'sibling' || p.url.startsWith('https://donate.'), p.url);
      continue;
    }
    const v = verden();
    v.send('click', klik(koeb(p.url)));
    ok(`produktet på ${p.product_key}s link`, v.kald[1]?.[1]?.produkt === p.product_key, JSON.stringify(v.kald));
  }
}

console.log(`\nsite-events: ${pass} bestået, ${fail} fejlet`);
process.exit(fail ? 1 : 0);
