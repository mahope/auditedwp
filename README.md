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
- `deliverables/` — downloadable document templates (DPA, NDA, etc.)
- `onboarding-manual.md` — operational manual for first client

## What is sold

The scanner, the CLI and the guides are free. EUComply Pro (WordPress plugin license) and the document templates are sold by Mahope, CVR 39413892, through Stripe payment links. `tools/stripe_products.json` lists every product; `"on_sale": false` means no page on the site may link to its checkout. DeskUptime Pro has that flag until its next desktop release, so those pages link to https://deskuptime.com/ instead.

- Refund policy: `site/refund/index.html`. Seller details are in the footer partial, the terms and the privacy policy.
- Buy links are tagged in `site/assets/site-events.js` with `client_reference_id=eucomply_<page>_<source>` and the visit's `utm_*` values, and a click sends the Umami event `checkout-klik`. `tools/test_site_events.mjs` tests it.
- `tools/check_buy_path.py` measures the live site after each deploy: sales pages, payment links, receipt page, license API and sitemap. It cannot see whether a payment link is active in Stripe.
- Merging to `main` also publishes the WordPress plugin version in `site/update.json` to installed plugins.

## License

The repository is MIT licensed (see `LICENSE`), except the WordPress plugin in `plugin/`, which is GPL v2 or later. The paid templates are not in this repository.

## Deploy

```sh
cd site
wrangler pages deploy . --project-name=auditedwp
```

Or use the deploy.sh script.