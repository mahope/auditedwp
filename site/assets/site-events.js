// Outbound-link, file-download and form-submission events for the self-hosted
// Umami (stats.mahoje.dk). Umami has no queue before its script has loaded, so
// every call goes through send(), which waits up to 15 s for window.umami and
// never throws. The names and prop keys are the ones the previous statistics script
// used, because that history is imported under the same names:
//   "Outbound Link: Click" {url}   a link to another host
//   "File Download" {url}          a link to a file type below (query removed)
//   "Form: Submission"             a valid form being submitted
//
// Buy links (buy.stripe.com) also carry the source of the visit on to Stripe:
//   client_reference_id=eucomply_<page>_<utm_source, "direct" or "other">
//   utm_*                          the campaign the tab was opened with
// and a click on one sends "checkout-klik" {produkt, kilde}. The utm values are
// kept in sessionStorage from the first page view that has any, so they end with
// the tab. Without JavaScript the plain payment link still works.
(function () {
  "use strict";

  var FILE_EXTENSIONS = ["pdf", "xlsx", "docx", "txt", "rtf", "csv", "exe", "key", "pps", "ppt", "pptx", "7z", "pkg",
    "rar", "gz", "zip", "avi", "mov", "mp4", "mpeg", "wmv", "midi", "mp3", "wav", "wma", "dmg"];

  var CHECKOUT_HOST = "buy.stripe.com";
  var UTM_KEYS = ["utm_source", "utm_medium", "utm_campaign", "utm_content", "utm_term"];
  var UTM_STORE = "eucomply_utm";
  // Payment link id -> product_key. tools/test_site_events.mjs compares this
  // with tools/stripe_products.json.
  var PRODUCTS = {
    "eVqbJ0dvdbaW55cgN9bMQ02": "transmute-desktop",
    "eVq00i4YH6UG69g0ObbMQ03": "eucomply-pro",
    "28E5kC3UDcf0btA2WjbMQ0f": "eucomply-pro-lifetime",
    "bJe7sK8aT4My7dk7czbMQ05": "eucomply-dpa",
    "4gM4gydvd92OapwgN9bMQ06": "eucomply-nis2-clauses",
    "aFafZg1Mv92OdBI8gDbMQ07": "eucomply-nda-clauses",
    "3cI7sK2Qz3IugNUgN9bMQ08": "eucomply-eaa-statement",
    "00wdR8bn5a6S0OWeF1bMQ09": "eucomply-report-kit",
    "eVqaEW0Iren855c68vbMQ0a": "eucomply-template-bundle",
    "fZu9AScr9a6SbtA68vbMQ0b": "eu-compliance-ebook-bundle"
  };

  function send(name, data) {
    var started = Date.now();
    (function attempt() {
      try {
        if (window.umami && typeof window.umami.track === "function") {
          if (data) window.umami.track(name, data);
          else window.umami.track(name);
          return;
        }
        if (Date.now() - started < 15000) setTimeout(attempt, 500);
      } catch (e) { /* statistics must never break the page */ }
    })();
  }

  // The campaign of this tab: what is stored wins, otherwise the current URL.
  function readCampaign() {
    var stored = null;
    try { stored = JSON.parse(sessionStorage.getItem(UTM_STORE)); } catch (e) { /* storage blocked or unreadable */ }
    if (stored && typeof stored === "object") return stored;
    var found = {}, any = false;
    try {
      var params = new URLSearchParams(location.search);
      UTM_KEYS.forEach(function (key) {
        var value = (params.get(key) || "").trim().slice(0, 150);
        if (value) { found[key] = value; any = true; }
      });
      if (any) sessionStorage.setItem(UTM_STORE, JSON.stringify(found));
    } catch (e) { /* the campaign still applies to this page */ }
    return found;
  }

  var campaign = readCampaign();

  function slug(text) {
    return String(text).replace(/[^A-Za-z0-9_-]+/g, "-").replace(/^-+|-+$/g, "");
  }

  function source() {
    // A source without a single allowed character is still a campaign, not direct.
    return slug(campaign.utm_source || "").slice(0, 60) || (campaign.utm_source ? "other" : "direct");
  }

  function pageName() {
    return slug(location.pathname || "").slice(0, 120) || "home";
  }

  // Idempotent: the parameters are set, never appended.
  function tagCheckout(a) {
    try {
      var url = new URL(a.href);
      if (url.host !== CHECKOUT_HOST) return;
      url.searchParams.set("client_reference_id", ("eucomply_" + pageName() + "_" + source()).slice(0, 200));
      UTM_KEYS.forEach(function (key) { if (campaign[key]) url.searchParams.set(key, campaign[key]); });
      a.href = url.toString();
    } catch (e) { /* the untagged link still sells */ }
  }

  function enclosingLink(node) {
    while (node && !(node.tagName && node.tagName.toLowerCase() === "a" && node.href)) node = node.parentNode;
    return node || null;
  }

  function onClick(event) {
    try {
      if (event.type === "auxclick" && event.button !== 1) return;
      var a = enclosingLink(event.target);
      if (!a || typeof a.href !== "string") return;
      if (a.host === CHECKOUT_HOST) {
        // Without the query, so one link stays one row in the statistics.
        var link = a.href.split("?")[0];
        tagCheckout(a);
        send("Outbound Link: Click", { url: link });
        send("checkout-klik", { produkt: PRODUCTS[link.split("/").pop()] || "ukendt", kilde: source() });
        return;
      }
      if (a.host && a.host !== location.host) {
        send("Outbound Link: Click", { url: a.href });
        return;
      }
      var url = a.href.split("?")[0];
      if (FILE_EXTENSIONS.indexOf(url.split(".").pop()) !== -1) send("File Download", { url: url });
    } catch (e) { /* see send() */ }
  }

  function onSubmit(event) {
    try {
      var form = event.target;
      if (form && (form.hasAttribute("novalidate") || form.checkValidity())) send("Form: Submission");
    } catch (e) { /* see send() */ }
  }

  document.addEventListener("click", onClick, true);
  document.addEventListener("auxclick", onClick, true);
  document.addEventListener("submit", onSubmit, true);

  // Tag the links up front as well, so "open in new tab" and "copy link" keep
  // the source. The script is deferred, so the document is parsed here. Links
  // added later are tagged on click.
  try {
    Array.prototype.forEach.call(document.querySelectorAll('a[href^="https://' + CHECKOUT_HOST + '/"]'), tagCheckout);
  } catch (e) { /* the click handler tags them */ }
})();
