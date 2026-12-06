# tokopedia-headless

Look up live prices, stock and seller details on [Tokopedia](https://www.tokopedia.com),
Indonesia's largest marketplace, from the command line or from an AI agent. No browser, no
Selenium, no Playwright: one Python file, about half a second per call, JSON out.

## What it's for

- **Price checks in Indonesia.** What does a rattan daybed, a commercial blender or a bag of
  arabica beans actually cost here, in rupiah, from real sellers, right now? `search` answers
  with dozens of listings at once; `product` breaks one listing down by variant (size, colour,
  model), each with its own price and stock.
- **Local sourcing.** Restrict results to sellers in a city or region (a Bali preset is
  built in) to find suppliers who can deliver bulky goods locally, or whose shop you can visit.
- **Comparing sellers.** Sort by price or rating, and weigh the results by sold counts
  ("500+ terjual"), review counts and official-store status.
- **Watching a listing.** `scripts/watch.py` polls a file of product URLs every 15 minutes and
  pings you on Telegram when a price moves, a variant appears, or an item sells out and comes
  back — see [Watching prices and stock](#watching-prices-and-stock).
- **Giving an AI agent Tokopedia.** The repo is also an [agent skill](https://agentskills.io).
  Drop it into Claude Code, Codex or any agent that reads `SKILL.md`, and it can answer "find
  me a beach umbrella under Rp500.000 from a Bali seller" by itself, then open the best
  listings to compare variants.

Most Tokopedia scrapers drive a real browser: seconds per page, a Chrome install, and they
break when the page layout changes. This one reads the same API the website reads, so results
come back as structured data in well under a second.

```text
$ toko.py search "kopi arabika" -n 2

| Item                                         | Price      | Rating | Sold         | Store / Location |
| :------------------------------------------- | :--------- | :----: | :----------: | :--------------- |
| Biji Kopi Arabika Mandailing Arabica Coff... | Rp396.800  | ⭐ 5.0 | 500+ terjual | … (Bekasi)       |
| Bibit Pohon Tanaman Kopi Arabika Yellow C... | Rp31.600   | ⭐ 4.9 | 500+ terjual | … (Bandung)      |
```

```text
$ toko.py product "https://www.tokopedia.com/<shop>/<product>"     (trimmed)

### Kursi Lipat Camping Gagang Kayu … - M-Kursi Hitam Handle

- Price: Rp209.000 (was Rp406.000, 49%) · Kejar Diskon until 2026-10-31 23:59:59
- varian: M-Kursi Hitam Handle, M-Kursi Khaki Handle, M-Kursi Hitam Klasik, …
  - M-Kursi Khaki Handle: Rp209.000 · stock 730 · https://www.tokopedia.com/…
  - M-Kursi Khaki Klasik: Rp214.000 · stock 199 · https://www.tokopedia.com/…
- Rating: 5 from 7 reviews · sold 80+
- Kondisi: Baru
```

## Install

Needs [uv](https://docs.astral.sh/uv/). The script declares its one dependency inline
(PEP 723), so there is nothing else to install.

```bash
git clone https://github.com/bradvatne/tokopedia-headless
uv run -q --script tokopedia-headless/scripts/toko.py search "kopi arabika"
```

On macOS and Linux the script is also directly executable: `./scripts/toko.py search …`.

To use it as an agent skill, clone it into your agent's skills folder and the agent picks it
up from `SKILL.md`:

```bash
git clone https://github.com/bradvatne/tokopedia-headless ~/.claude/skills/tokopedia-headless   # Claude Code
git clone https://github.com/bradvatne/tokopedia-headless ~/.codex/skills/tokopedia-headless    # Codex
```

## Usage

```bash
toko.py search "<query>" [-n 10] [--page 2] [--json]
               [--sort relevant|lowest_price|highest_price|highest_rating|newest]
               [--fcity <city ids> | --bali]
toko.py product "<product url>" [--json]
```

**search** returns title, price, original price and discount, rating, review count, sold count,
shop, shop city, official-store flag, image and URL, plus the total match count.

`--fcity` limits results to sellers in the given cities. Filter by location on tokopedia.com and
copy the `fcity=` value from the URL. `--bali` is a built-in preset covering every regency in
Bali.

**product** returns:

- every variant with its option name, price, stock and URL
- active discount campaign and end date
- stock, preorder days, condition, minimum order, weight
- rating, review count, sold count
- shop name, official-store and power-merchant flags
- the specs table, full description and full-size image URLs

It accepts any product URL, tracking parameters included.

## Watching prices and stock

`scripts/watch.py` polls a list of product URLs and sends a Telegram message when a price
changes, a variant appears or disappears, an item sells out, or it comes back in stock.

```bash
uv run -q --script scripts/watch.py --test                  # check Telegram works
uv run -q --script scripts/watch.py -f urls.txt             # loop, every 15 min
uv run -q --script scripts/watch.py -f urls.txt --once      # single pass, for cron
```

`urls.txt` holds one product URL per line; blank lines and lines starting with `#` are
ignored, and tracking parameters are stripped.

Telegram credentials come from the environment:

```bash
export TELEGRAM_BOT_TOKEN=…   # token from @BotFather
export TELEGRAM_CHAT_ID=…     # your chat id, or a group/channel id
```

Without them the watcher still runs and prints changes to the console.

Other flags: `--interval` seconds between cycles (default 900, minimum 60), `--state` for the
state file path, and `--delay-min` / `--delay-max` for the pause between products.

### How it behaves

- **First run:** it records each product's current price and stock silently as the baseline.
  Alerts only start from the second check.
- **Variants:** each variant is tracked separately, so you get
  `Price [Khaki]: Rp214.000 → Rp199.000 (-7.0%)` rather than a single product-level number.
- **What triggers an alert:**
  - Any price change, including a new or removed variant.
  - Sold out, and back in stock.
  - Plain quantity changes (730 → 727) are silent by default, because they happen with every
    sale. Add `--any-stock-change` to get them anyway.
- **State:** last-seen values are saved in `watch_state.json` (atomic writes). A restart doesn't
  repeat alerts or lose the baseline.
- **Live editing:** the URL file is re-read every cycle, so you can add or remove products while
  it runs.
- **Failures:** if one product fails 5 checks in a row, you get a single "can't fetch" warning,
  which usually means the listing was removed or you're being blocked.
- **Being gentle:**
  - There's a minimum interval of 60 seconds.
  - A random 2–5 second pause separates products.
  - The interval has ±10% jitter. Heavy crawling is the fastest way to get these endpoints
    locked down, as noted in [Limits](#limits).

### Running it 24/7

A free VPS isn't ideal, because datacenter IPs are untested against Akamai and may get blocked
(see [Limits](#limits)). A home machine or Raspberry Pi is the safer bet.

For cron, use `--once` every 15 minutes:

```cron
*/15 * * * * cd /path/to/tokopedia-headless && TELEGRAM_BOT_TOKEN=… TELEGRAM_CHAT_ID=… uv run -q --script scripts/watch.py -f urls.txt --once
```

Or keep the loop mode running under systemd or tmux.

## How it works without a browser

Tokopedia's API sits behind Akamai Bot Manager, which rejects ordinary HTTP clients by their
TLS and HTTP/2 fingerprint, before any cookie or JavaScript check. Even with a browser user
agent, `curl` and HTTP/2 `httpx` get their stream reset, and `requests` and HTTP/1.1 `httpx`
hang until they time out. [curl_cffi](https://github.com/lexiforest/curl_cffi) reproduces
Chrome's handshake, and that alone is enough. From there both commands call the GraphQL API
(`gql.tokopedia.com`) the website itself uses.

## When the product lookup breaks

`scripts/pdp_main_info.graphql` is the product query, captured from tokopedia.com. If Tokopedia
changes its schema, `product` falls back to parsing the server-rendered page (slower, around
10s) and keeps working. If that fails too, capture a fresh query:

1. Open any product page in Chrome with DevTools → Network, filter for `PDPMainInfo`.
2. Copy the request payload. It is a one-element array.
3. Save the `query` string from it over `scripts/pdp_main_info.graphql`.

## Headless Chrome, if you need it

For things the API does not cover (clicking through filters, checkout flows), real headless
Chrome also works, with two adjustments. Default Playwright headless is rejected
(`ERR_HTTP2_PROTOCOL_ERROR`) because its user agent says `HeadlessChrome`. Set a stock Chrome
user agent and launch with `--disable-blink-features=AutomationControlled`.

## Limits

- Tested in October 2026 from a home connection: 40 back-to-back searches in 11 seconds with
  no throttling. Datacenter IPs and bulk crawling are untested, and heavy crawling is the
  fastest way to get these endpoints locked down for everyone. Keep it to human-scale lookups.
- Reviews are not covered. For a fuller Python library with reviews and mobile pricing, see
  [tokopaedi](https://github.com/hilmiazizi/tokopaedi), which uses the same approach.

## Disclaimer

Unofficial and not affiliated with Tokopedia. It reads the same public data the website shows
any visitor, through the endpoints the website itself calls. You are responsible for using it
within Tokopedia's terms.

## License

MIT
