#!/usr/bin/env -S uv run -q --script
# /// script
# requires-python = ">=3.9"
# dependencies = ["curl_cffi"]
# ///
"""
Watch Tokopedia products for price / stock changes and notify via Telegram.

  watch.py --file urls.txt                  # loop forever, check every 15 min

  watch.py --file urls.txt --once           # single pass (for cron / systemd timer)
  watch.py --test                           # send a test Telegram message

urls.txt: one product URL per line. Blank lines and lines starting with # are ignored.
The file is re-read on every cycle, so you can add/remove products without restarting.

Telegram credentials come from the environment:
  TELEGRAM_BOT_TOKEN   token from @BotFather
  TELEGRAM_CHAT_ID     your chat id (or a group/channel id)
Without them, changes are only printed to the console.

State is kept in a JSON file (default: watch_state.json) so restarts don't re-alert.
The first time a URL is seen it is recorded silently as the baseline.
"""

import argparse
import html
import json
import os
import random
import re
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import toko  # noqa: E402

FAIL_ALERT_AFTER = 5  # consecutive failures before a "can't fetch" alert
MIN_INTERVAL = 60  # seconds; be gentle with Tokopedia
SINGLE = "(single)"  # variant key for products without variants

TELEGRAM_BOT_TOKEN = ""  # telegram bot token
TELEGRAM_CHAT_ID = ""  # telegram chat id


def log(msg):
    print(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}", flush=True)


# ---------- input / state ----------


def read_urls(path):
    urls, seen = [], set()
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        url = toko.strip_query(line.split()[0])
        if url not in seen:
            seen.add(url)
            urls.append(url)
    return urls


def load_state(path):
    p = Path(path)
    if p.exists():
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except Exception as e:
            log(f"state file unreadable ({e}); starting fresh")
    return {}


def save_state(path, state):
    tmp = Path(str(path) + ".tmp")
    tmp.write_text(json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)  # atomic


# ---------- snapshot / diff ----------


def to_int(v):
    digits = re.sub(r"\D", "", str(v if v is not None else ""))
    return int(digits) if digits else None


def rp(n):
    return "-" if n is None else "Rp" + f"{n:,}".replace(",", ".")


def snapshot(d):
    variants = {}
    for v in d.get("variants") or []:
        key = v.get("option") or v.get("url") or "?"
        variants[key] = {
            "price": to_int(v.get("price")),
            "stock": to_int(v.get("stock")),
            "url": v.get("url"),
        }
    if not variants:
        variants[SINGLE] = {
            "price": to_int(d.get("price")),
            "stock": to_int(d.get("stock")),
            "url": d.get("url"),
        }
    return {"title": d.get("title") or "", "url": d.get("url"), "variants": variants}


def diff(old, new, any_stock_change):
    """Return a list of human-readable change lines (plain text)."""
    changes = []
    for key, n in new["variants"].items():
        label = "" if key == SINGLE else f" [{key}]"
        o = old["variants"].get(key)
        if o is None:
            changes.append(
                f"🆕 New variant{label}: {rp(n['price'])}, stock {n['stock']}"
            )
            continue
        if o["price"] != n["price"]:
            if o["price"] is not None and n["price"] is not None:
                pct = (n["price"] - o["price"]) / o["price"] * 100
                icon = "📉" if n["price"] < o["price"] else "📈"
                changes.append(
                    f"{icon} Price{label}: {rp(o['price'])} → {rp(n['price'])} ({pct:+.1f}%)"
                )
            else:
                changes.append(f"💲 Price{label}: {rp(o['price'])} → {rp(n['price'])}")
        os_, ns = o["stock"], n["stock"]
        if os_ != ns and os_ is not None and ns is not None:
            if os_ == 0 and ns > 0:
                changes.append(f"🟢 Back in stock{label}: {ns} available")
            elif ns == 0:
                changes.append(f"🔴 Sold out{label}")
            elif any_stock_change:
                changes.append(f"📦 Stock{label}: {os_} → {ns}")
    for key in old["variants"]:
        if key not in new["variants"]:
            label = "" if key == SINGLE else f" [{key}]"
            changes.append(f"🗑 Variant removed{label}")
    return changes


# ---------- telegram ----------


def telegram_configured():
    return bool(TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID)


def send_telegram(text):
    """text is HTML (parse_mode=HTML). Returns True on success."""
    token = TELEGRAM_BOT_TOKEN
    chat = TELEGRAM_CHAT_ID
    if not (token and chat):
        log(
            "telegram not configured; message was:\n"
            + re.sub(r"<[^>]+>", "", html.unescape(text))
        )
        return False
    data = urllib.parse.urlencode(
        {
            "chat_id": chat,
            "text": text[:4000],
            "parse_mode": "HTML",
            "disable_web_page_preview": "true",
        }
    ).encode()
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/sendMessage", data=data
    )
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                if r.status == 200:
                    return True
        except Exception as e:
            log(f"telegram send failed (attempt {attempt + 1}): {e}")
        time.sleep(2 * (attempt + 1))
    return False


def format_message(snap, changes):
    lines = [f"<b>{html.escape(snap['title'][:150])}</b>"]
    lines += [html.escape(c) for c in changes]
    lines.append(html.escape(snap["url"] or ""))
    return "\n".join(lines)


# ---------- main loop ----------


def check_all(urls, state, args):
    fails = state.setdefault("__fails__", {})
    for i, url in enumerate(urls):
        if i:
            time.sleep(random.uniform(args.delay_min, args.delay_max))
        try:
            data = toko.product(url)
        except Exception as e:
            fails[url] = fails.get(url, 0) + 1
            log(f"FAILED {url}: {e} ({fails[url]} in a row)")
            if fails[url] == FAIL_ALERT_AFTER:
                send_telegram(
                    f"⚠️ Can't fetch (failed {FAIL_ALERT_AFTER}x in a row; removed or blocked?)\n{html.escape(url)}"
                )
            save_state(args.state, state)
            continue
        fails.pop(url, None)

        new = snapshot(data)
        new["checked_at"] = datetime.now().isoformat(timespec="seconds")
        old = state.get(url)
        if old is None:
            log(f"baseline: {new['title'][:60]} ({len(new['variants'])} variant(s))")
        else:
            changes = diff(old, new, args.any_stock_change)
            if changes:
                log(f"CHANGED: {new['title'][:60]}: " + "; ".join(changes))
                send_telegram(format_message(new, changes))
            else:
                log(f"unchanged: {new['title'][:60]}")
        state[url] = new
        save_state(args.state, state)

    # forget products removed from the file
    for k in [k for k in state if k != "__fails__" and k not in urls]:
        del state[k]
    save_state(args.state, state)


def main():
    ap = argparse.ArgumentParser(
        description="Watch Tokopedia products and notify on Telegram."
    )
    ap.add_argument(
        "--file",
        "-f",
        default="urls.txt",
        help="text file with one product URL per line",
    )
    ap.add_argument(
        "--state",
        default="watch_state.json",
        help="where to keep last-seen prices/stock",
    )
    ap.add_argument(
        "--interval", type=int, default=900, help="seconds between cycles (min 60)"
    )
    ap.add_argument(
        "--once", action="store_true", help="run one pass and exit (for cron)"
    )
    ap.add_argument(
        "--any-stock-change",
        action="store_true",
        help="alert on every stock quantity change (default: only sold out / back in stock)",
    )
    ap.add_argument(
        "--delay-min", type=float, default=2.0, help="min seconds between products"
    )
    ap.add_argument(
        "--delay-max", type=float, default=5.0, help="max seconds between products"
    )
    ap.add_argument(
        "--test", action="store_true", help="send a test Telegram message and exit"
    )
    args = ap.parse_args()

    if args.test:
        ok = send_telegram("✅ tokopedia watcher: Telegram is configured correctly.")
        print(
            "sent" if ok else "not sent (check TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID)"
        )
        sys.exit(0 if ok else 1)

    if not Path(args.file).exists():
        sys.exit(f"URL file not found: {args.file}")
    args.interval = max(args.interval, MIN_INTERVAL)
    state = load_state(args.state)

    first = True
    try:
        while True:
            urls = read_urls(args.file)
            if not urls:
                log("no URLs in file")
            else:
                if first and not args.once and telegram_configured():
                    send_telegram(
                        f"👀 Watching {len(urls)} Tokopedia product(s), every {args.interval // 60} min."
                    )
                log(f"checking {len(urls)} product(s)")
                check_all(urls, state, args)
            first = False
            if args.once:
                break
            time.sleep(args.interval * random.uniform(0.9, 1.1))
    except KeyboardInterrupt:
        log("stopped")


if __name__ == "__main__":
    main()
