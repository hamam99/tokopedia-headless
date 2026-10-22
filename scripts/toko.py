#!/usr/bin/env -S uv run -q --script
# /// script
# requires-python = ">=3.9"
# dependencies = ["curl_cffi"]
# ///
"""
Headless Tokopedia search and product lookup. No browser.

Tokopedia sits behind Akamai Bot Manager, which drops plain curl/requests at the
TLS/HTTP2 layer. curl_cffi impersonates Chrome's handshake, which is enough:
both search and product detail go straight to gql.tokopedia.com. The product
query (pdp_main_info.graphql) was captured from the live site; if Tokopedia
changes its schema and rejects it, product() falls back to the server-rendered
Apollo cache (window.__cache) in the product page HTML.

  toko.py search "<query>" [--fcity IDS | --bali] [--limit N] [--page N] [--sort ...] [--json]
  toko.py product <url> [--json]
"""

import argparse
import json
import sys
import time
import urllib.parse
from pathlib import Path

from curl_cffi import requests

GQL_SEARCH = "https://gql.tokopedia.com/graphql/SearchProductQueryV4"
GQL_PDP = "https://gql.tokopedia.com/graphql/PDPMainInfo"
PDP_QUERY_FILE = Path(__file__).resolve().parent / "pdp_main_info.graphql"
HOME = "https://www.tokopedia.com/"

# Tokopedia fcity IDs covering all Bali regencies & cities
BALI_FCITY_IDS = "258,259,260,261,262,263,264,265,476,266"

SORT_MAP = {
    "relevant": "23",
    "lowest_price": "3",
    "highest_price": "4",
    "highest_rating": "5",
    "newest": "9",
}

SEARCH_QUERY = """query SearchProductQueryV4($params: String!) {
  ace_search_product_v4(params: $params) {
    header { totalData }
    data { products {
      id name price originalPrice discountPercentage ratingAverage countReview url imageUrl
      labelGroups { position title }
      shop { name city isOfficial isPowerBadge }
    } }
  }
}"""

GQL_HEADERS = {
    "X-Source": "tokopedia-lite",
    "X-Device": "desktop-0.0",
    "Origin": "https://www.tokopedia.com",
    "Referer": HOME,
}


def session():
    return requests.Session(impersonate="chrome")


def strip_query(url):
    return url.split("?")[0] if url else url


def search(query, limit=10, page=1, sort_by="relevant", fcity=None):
    rows = max(1, min(limit, 200))
    params = {
        "device": "desktop",
        "navsource": "",
        "ob": SORT_MAP.get(sort_by, "23"),
        "page": str(page),
        "q": query,
        "related": "true",
        "rows": str(rows),
        "safe_search": "false",
        "scheme": "https",
        "source": "search",
        "st": "product",
        "start": str((page - 1) * rows),
    }
    if fcity:
        params["fcity"] = fcity
    payload = [{
        "operationName": "SearchProductQueryV4",
        "variables": {"params": urllib.parse.urlencode(params)},
        "query": SEARCH_QUERY,
    }]
    s = session()
    last_err = None
    for attempt in range(3):
        try:
            r = s.post(GQL_SEARCH, json=payload, headers=GQL_HEADERS, timeout=20)
            if r.status_code == 200:
                block = r.json()[0]["data"]["ace_search_product_v4"]
                break
            last_err = f"HTTP {r.status_code}: {r.text[:200]}"
        except Exception as e:  # stream resets surface as exceptions
            last_err = str(e)
        time.sleep(1.5 * (attempt + 1))
    else:
        raise RuntimeError(f"search failed after retries: {last_err}")

    out = []
    for p in block["data"]["products"]:
        labels = [l.get("title", "") for l in p.get("labelGroups") or []]
        sold = next((t for t in labels if "terjual" in t), None)
        disc = p.get("discountPercentage")
        out.append({
            "id": p.get("id"),
            "title": p.get("name", ""),
            "price": p.get("price", ""),
            "original_price": p.get("originalPrice") or None,
            "discount": f"{disc}%" if disc else None,
            "rating": p.get("ratingAverage") or None,
            "reviews": p.get("countReview") or 0,
            "sold": sold,
            "shop": (p.get("shop") or {}).get("name", ""),
            "location": (p.get("shop") or {}).get("city", ""),
            "official_store": (p.get("shop") or {}).get("isOfficial", False),
            "image": p.get("imageUrl"),
            "url": strip_query(p.get("url", "")),
        })
    return {"total": block["header"]["totalData"], "products": out[:limit]}


def _extract_cache(html):
    marker = "window.__cache="
    i = html.find(marker)
    if i < 0:
        return None
    obj, _ = json.JSONDecoder().raw_decode(html[i + len(marker):])
    return obj


def _resolver(cache):
    def resolve(v, depth=0):
        if depth > 40:
            return v
        if isinstance(v, dict):
            if v.get("type") == "id" and "id" in v and v["id"] in cache:
                return resolve(cache[v["id"]], depth + 1)
            return {k: resolve(x, depth + 1) for k, x in v.items() if k != "__typename"}
        if isinstance(v, list):
            return [resolve(x, depth + 1) for x in v]
        return v
    return resolve


def _pdp_via_gql(s, shop_domain, product_key):
    variables = {
        "productKey": product_key,
        "shopDomain": shop_domain,
        "layoutID": "",
        "extraPayload": "",
        "queryParam": "",
        "source": "P1",
        # The anonymous-visitor default the site itself sends; only shipping
        # estimates depend on it.
        "userLocation": {"addressID": "", "districtID": "2274", "postalCode": "", "latlon": "", "cityID": "176"},
    }
    payload = [{"operationName": "PDPMainInfo", "variables": variables, "query": PDP_QUERY_FILE.read_text()}]
    headers = {**GQL_HEADERS, "X-Device": "desktop", "X-Tkpd-Akamai": "pdpMainInfo", "X-Tkpd-Lite-Service": "zeus", "Accept-Language": "id-ID"}
    for attempt in range(3):
        try:
            r = s.post(GQL_PDP, json=payload, headers=headers, timeout=15)
            if r.status_code == 200:
                main = (r.json()[0].get("data") or {}).get("pdpMainInfo")
                if main and main.get("components"):
                    return main
                return None  # schema rejected or listing gone: let the HTML path decide
        except Exception:
            pass
        time.sleep(1.5 * (attempt + 1))
    return None


def _pdp_via_html(s, url):
    # Roughly half of product page fetches get a ~22KB client-render shell with
    # an empty cache, at random; a retry on the SAME session clears it. Fresh
    # sessions stall (0 bytes, no response) far more often, so warm once
    # (Akamai _abck/bm_sz cookies) and only re-warm after a stall.
    cache, warm = None, True
    for attempt in range(6):
        try:
            if warm:
                s.get(HOME, timeout=12)
                warm = False
            r = s.get(url, timeout=12, headers={"Referer": HOME})
            cache = _extract_cache(r.text) if r.status_code == 200 else None
        except Exception:
            cache, warm = None, True
        if cache:
            break
        time.sleep(1)
    if not cache:
        return None, {}
    resolve = _resolver(cache)
    root = cache.get("ROOT_QUERY", {})
    main_key = next((k for k in root if k.startswith("pdpMainInfo(")), None)
    if not main_key:
        return None, {}
    main = resolve(root[main_key])
    basic_key = next((k for k in cache if k.startswith("pdpBasicInfo")), None)
    if basic_key:
        main.setdefault("data", {})["basicInfo"] = resolve(cache[basic_key])
    rating_key = next((k for k in root if k.startswith("productrevGetProductRatingAndTopics(")), None)
    rating = resolve(root[rating_key]).get("rating", {}) if rating_key else {}
    return main, rating


def product(url):
    url = strip_query(url)
    path = urllib.parse.urlparse(url).path.strip("/").split("/")
    if len(path) < 2:
        raise RuntimeError("expected a product URL like https://www.tokopedia.com/<shop>/<product>")
    s = session()
    main, rating = _pdp_via_gql(s, path[0], path[1]), {}
    if not main:
        main, rating = _pdp_via_html(s, url)
    if not main:
        raise RuntimeError("no product data from GraphQL or the page cache (removed listing, or blocked)")

    comps = {c.get("name"): (c.get("data") or [{}]) for c in main.get("components") or []}
    content = comps.get("product_content", [{}])[0]
    detail = comps.get("product_detail", [{}])[0]
    variants = comps.get("new_variant_options", [{}])[0]
    media = comps.get("product_media", [{}])[0]
    basic = (main.get("data") or {}).get("basicInfo") or {}

    price = content.get("price") or {}
    preorder = content.get("preorder") or {}
    campaign = content.get("campaign") or {}
    disc = str(price.get("discPercentage") or "").rstrip("%")
    stats = basic.get("stats") or {}
    tx = basic.get("txStats") or {}
    return {
        "title": content.get("name") or basic.get("alias", ""),
        "price": price.get("priceFmt"),
        "original_price": price.get("slashPriceFmt") or None,
        "discount": f"{disc}%" if disc and disc != "0" else None,
        "campaign": campaign.get("campaignTypeName") or None,
        "campaign_ends": campaign.get("endDate") if campaign.get("campaignTypeName") else None,
        "stock": (content.get("stock") or {}).get("value"),
        "preorder_days": preorder.get("preorderInDays") if preorder.get("isActive") else None,
        "condition": basic.get("condition"),
        "min_order": basic.get("minOrder"),
        "weight_kg": basic.get("weight"),
        "status": basic.get("status"),
        "rating": rating.get("ratingScore") or stats.get("rating"),
        "reviews": stats.get("countReview"),
        "sold": tx.get("itemSoldFmt") or tx.get("countSold"),
        "shop": basic.get("shopName"),
        "official_store": content.get("isOS"),
        "power_merchant": content.get("isPowerMerchant"),
        "cod": content.get("isCOD"),
        "specs": {c.get("title"): c.get("subtitle") for c in detail.get("content", []) if c.get("title")},
        "description": (detail.get("productDetailDescription") or {}).get("content", ""),
        "variants": [
            {
                "option": " / ".join(c.get("optionName") or []) if isinstance(c.get("optionName"), list) else c.get("optionName"),
                "price": c.get("priceFmt"),
                "stock": (c.get("stock") or {}).get("stock"),
                "url": strip_query(c.get("productURL")),
            }
            for c in variants.get("children", [])
        ],
        "variant_options": [
            {"name": v.get("name"), "values": [o.get("value") for o in v.get("option", [])]}
            for v in variants.get("variants", [])
        ],
        # GraphQL aliases the media fields to camelCase; the page cache keeps the raw names
        "images": [m.get("urlMaxRes") or m.get("URLMaxRes") or m.get("urlOriginal") or m.get("URLOriginal")
                   for m in media.get("media", []) if m.get("type") == "image"],
        "url": basic.get("url") or url,
    }


def print_search(res, query, fcity):
    tag = f" (fcity {fcity})" if fcity else ""
    prods = res["products"]
    if not prods:
        print(f"No products found for '{query}'{tag}")
        return
    print(f"\n### Tokopedia: \"{query}\"{tag} ({len(prods)} of {res['total']:,})\n")
    print("| Item | Price | Rating | Sold | Store / Location | Link |")
    print("| :--- | :--- | :---: | :---: | :--- | :---: |")
    for p in prods:
        title = p["title"].replace("|", "-")
        title = title[:57] + "..." if len(title) > 60 else title
        price = p["price"] + (f" *({p['discount']})*" if p.get("discount") else "")
        rating = f"⭐ {p['rating']}" if p.get("rating") else "-"
        store = f"{p['shop']} ({p['location']})" if p.get("location") else p["shop"]
        print(f"| {title} | {price} | {rating} | {p['sold'] or '-'} | {store} | [View]({p['url']}) |")


def print_product(d):
    print(f"\n### {d['title']}\n")
    price = d["price"] or "-"
    if d.get("original_price"):
        price += f" (was {d['original_price']}, {d['discount']})"
    if d.get("campaign"):
        price += f" · {d['campaign']} until {d['campaign_ends']}"
    print(f"- **Price:** {price}")
    for opt in d["variant_options"]:
        print(f"- **{opt['name']}:** {', '.join(v for v in opt['values'] if v)}")
    for v in d["variants"]:
        print(f"  - {v['option'] or '?'}: {v['price']} · stock {v['stock']} · {v['url']}")
    print(f"- **Shop:** {d['shop']}" + (" (Official Store)" if d.get("official_store") else ""))
    print(f"- **Rating:** {d['rating'] or '-'} from {d['reviews'] or 0} reviews · sold {d['sold'] or 0}")
    print(f"- **Stock:** {d['stock']}" + (f" · preorder {d['preorder_days']} days" if d.get("preorder_days") else ""))
    for k, v in d["specs"].items():
        print(f"- **{k}:** {v}")
    if d["description"]:
        desc = d["description"].strip()
        print(f"\n**Deskripsi:**\n{desc[:1500]}{'…' if len(desc) > 1500 else ''}")
    print(f"\n{d['url']}")


def main():
    ap = argparse.ArgumentParser(description="Headless Tokopedia search / product lookup (no browser).")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("search")
    s.add_argument("query")
    loc = s.add_mutually_exclusive_group()
    loc.add_argument("--fcity", help="Comma-separated Tokopedia city IDs (the fcity= value in a filtered search URL)")
    loc.add_argument("--bali", action="store_const", const=BALI_FCITY_IDS, dest="fcity", help="Preset: sellers anywhere in Bali")
    s.add_argument("--limit", "-n", type=int, default=10)
    s.add_argument("--page", type=int, default=1)
    s.add_argument("--sort", choices=list(SORT_MAP), default="relevant")
    s.add_argument("--json", action="store_true")
    p = sub.add_parser("product")
    p.add_argument("url")
    p.add_argument("--json", action="store_true")
    args = ap.parse_args()

    try:
        if args.cmd == "search":
            res = search(args.query, args.limit, args.page, args.sort, args.fcity)
            if args.json:
                print(json.dumps(res, indent=2, ensure_ascii=False))
            else:
                print_search(res, args.query, args.fcity)
        else:
            d = product(args.url)
            if args.json:
                print(json.dumps(d, indent=2, ensure_ascii=False))
            else:
                print_product(d)
    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
