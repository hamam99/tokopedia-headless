---
name: tokopedia-headless
description: Search Tokopedia and read product details (live IDR prices, variants, stock, sold counts, ratings, shop, specs, description) headless over HTTP, no browser. Filters by seller city. Use for Tokopedia prices, listings, product lookups or Indonesian e-commerce research.
---

# Tokopedia (headless)

`scripts/toko.py` talks to Tokopedia's own GraphQL API. No browser, ~0.5s per call.
`uv` installs its one dependency (`curl_cffi`) on first run.

```bash
uv run -q --script <skill-dir>/scripts/toko.py search "<query>" [-n 10] [--page 2] \
    [--sort relevant|lowest_price|highest_price|highest_rating|newest] \
    [--fcity <ids> | --bali] [--json]
uv run -q --script <skill-dir>/scripts/toko.py product "<product url>" [--json]
```

- `search` returns title, price, discount, rating, sold ("80+ terjual"), shop, city and URL.
  `--fcity` takes the comma-separated city IDs from a location-filtered search URL on
  tokopedia.com; `--bali` is a preset for every Bali regency.
- `product` returns each variant with its own price and stock, any discount campaign and
  its end date, stock, preorder, condition, specs, full description and images. It takes
  any product URL, including the ones `search` returns.
- Prefer `--json` when processing results; the default output is a Markdown table.

## Non-obvious

- Akamai Bot Manager drops plain `curl`/`requests` at the TLS/HTTP2 layer. `curl_cffi`
  impersonating Chrome passes cold, without cookies. Do not switch to a browser to get
  past it.
- Zero results with `"total": 0` is a genuinely empty search, not a block.
- The product query lives in `scripts/pdp_main_info.graphql`, captured from the site. If
  Tokopedia changes its schema, the script falls back to parsing the product page HTML
  (slower, ~10s, retries an intermittent empty shell). If both fail, the query needs
  re-capturing; see the README.
- Default Playwright headless Chrome is rejected (`ERR_HTTP2_PROTOCOL_ERROR`) because of
  its `HeadlessChrome` user agent. For click-through tasks the API does not cover, launch
  with a stock Chrome user agent and `--disable-blink-features=AutomationControlled`.
- Be gentle: one query at a time, no bulk crawling.
