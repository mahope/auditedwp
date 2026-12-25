# README — AuditedWP site

This directory is deployed to **Cloudflare Pages**.
Live URL: https://mahope.github.io/auditedwp
Custom domain (pending): auditedwp.com

## Structure

- `index.html` — landing page EN
- `de/index.html` — landing page DE (DACH market)
- `sample/index.html` — sample audit trail preview
- `template/index.html` — free NIS2 vendor-clause template
- `site/store/index.html` — compliance document store (Stripe, betalte skabeloner)
- `onboarding-manual.md` — operational manual for first client

## What is sold

The scanner, the CLI and the guides are free. EUComply Pro (WordPress plugin license) and the document templates are sold by Mahope, CVR 39413892, through Stripe payment links. `tools/stripe_products.json` lists every product; `"on_sale": false` means no page on the site may link to its checkout. DeskUptime Pro has that flag until its next desktop release, so those pages link to https://deskuptime.com/ instead and must say it is not on sale right now (`tools/check_cta.py`).

- Refund policy: `site/refund/index.html`. Seller details are in the footer partial, the terms and the privacy policy.
- Buy links are tagged in `site/assets/site-events.js` with `client_reference_id=eucomply_<page>_<source>` and the visit's `utm_*` values, and a click sends the Umami event `checkout-klik`. `tools/test_site_events.mjs` tests it.
- `tools/check_buy_path.py` measures the live site after each deploy: sales pages, payment links, receipt page, license API and sitemap. It cannot see whether a payment link is active in Stripe.
- Merging to `main` also publishes the WordPress plugin version in `site/update.json` to installed plugins.

## Titles, descriptions and structured data

`tools/apply_shell.py` writes the `<head>` of every page. A description over 155 characters is shortened to its last whole sentence, or cut at a word with "…". Hand-written titles live in `TITLE_OVERRIDES`; pages whose visible FAQ headings or numbered reviews are also published as JSON-LD are listed in `FAQ_HEADING_PAGES` and `ITEM_LIST_PAGES`.

`tools/seo_check.py` (part of `tools/quality_gate.sh`) fails on a description that is cut off or has no closing punctuation (in the meta tag and in JSON-LD), on two indexable pages with the same title, and on invalid JSON-LD. It cannot see a cut that happens to read as a full sentence, so write the description by hand when the gate reports an ellipsis. After editing pages: run `apply_shell.py`, commit, then run it again and commit `site/sitemap.xml`, because `lastmod` is read from the git history.

## License

The repository is MIT licensed (see `LICENSE`), except the WordPress plugin in `plugin/`, which is GPL v2 or later. The paid templates are not in this repository.

## Deploy

```sh
cd site
wrangler pages deploy . --project-name=auditedwp
```

Or use the deploy.sh script.