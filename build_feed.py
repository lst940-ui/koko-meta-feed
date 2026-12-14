#!/usr/bin/env python3
"""Build Meta Commerce catalog CSV from koko077.com public storefront product JSON.
Source: https://koko077.com/products.json (only ACTIVE products published to the Online Store appear there).
No Shopify Admin token needed. Read-only."""
import csv, html, io, json, re, sys, time, urllib.request
from datetime import datetime, timezone

STORE = "https://koko077.com"
CURRENCY = "USD"
BRAND = "KOKO"
UA = "Mozilla/5.0 (compatible; koko-meta-feed/1.0)"

FAITH_BASE = re.compile(r"\b(christian|christianity|jesus|faith|cross|crosses|bible|biblical|god|gods|catholic|catholicism)\b", re.I)
# clearly Christian items that don't use the base words (Virgin Mary, Guadalupe, Christ, nativity, saints...)
FAITH_EXTRA = re.compile(r"\b(christ|crucifix|crucifixion|virgin mary|mother mary|guadalupe|nativity|saint [a-z]+|st\.? benedict|orthodox|rosary|eucharist|archangel|lion of judah|crown of thorns|templar)\b", re.I)

GPC = {
    "hoodie": "Apparel & Accessories > Clothing > Shirts & Tops",
    "sweatshirt": "Apparel & Accessories > Clothing > Shirts & Tops",
    "t-shirt": "Apparel & Accessories > Clothing > Shirts & Tops",
    "shirt": "Apparel & Accessories > Clothing > Shirts & Tops",
    "polo": "Apparel & Accessories > Clothing > Shirts & Tops",
    "jersey": "Apparel & Accessories > Clothing > Shirts & Tops",
    "quarter": "Apparel & Accessories > Clothing > Shirts & Tops",
    "jacket": "Apparel & Accessories > Clothing > Outerwear > Coats & Jackets",
    "shorts": "Apparel & Accessories > Clothing > Shorts",
    "pants": "Apparel & Accessories > Clothing > Pants",
    "loungewear": "Apparel & Accessories > Clothing",
}
def gpc_for(ptype, title):
    s = (ptype + " " + title).lower()
    for k in ["shorts", "pants", "loungewear", "jacket", "hoodie", "sweatshirt", "polo", "jersey", "quarter", "t-shirt", "shirt"]:
        if k in (ptype.lower() or "") :
            return GPC[k]
    for k in ["shorts", "pants", "jacket", "hoodie", "sweatshirt", "polo", "jersey", "t-shirt", "shirt"]:
        if k in s:
            return GPC[k]
    return "Apparel & Accessories > Clothing"

def fetch_json(url, tries=5):
    last = None
    for t in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.loads(r.read().decode("utf-8"))
        except Exception as e:
            last = e
            time.sleep(2 * (t + 1))
    raise RuntimeError(f"fetch failed {url}: {last}")

def fetch_products():
    out, page = [], 1
    while True:
        d = fetch_json(f"{STORE}/products.json?limit=250&page={page}")
        ps = d.get("products", [])
        if not ps:
            break
        out += ps
        page += 1
        if page > 60:
            break
        time.sleep(0.3)
    # de-dup by id
    seen, uniq = set(), []
    for p in out:
        if p["id"] in seen:
            continue
        seen.add(p["id"]); uniq.append(p)
    return uniq

def strip_html(s):
    s = s or ""
    s = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", s)
    s = re.sub(r"(?i)<br\s*/?>", "\n", s)
    s = re.sub(r"(?i)</(p|div|li|h[1-6]|tr|ul|ol|table)>", "\n", s)
    s = re.sub(r"(?i)<li[^>]*>", "- ", s)
    s = re.sub(r"<[^>]+>", " ", s)
    s = html.unescape(s)
    s = s.replace("\u00a0", " ")
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in s.splitlines()]
    s = "\n".join(ln for ln in lines if ln)
    return s.strip()

def trim(s, n):
    if len(s) <= n:
        return s
    cut = s[: n - 1]
    sp = cut.rfind(" ")
    if sp > n * 0.8:
        cut = cut[:sp]
    return cut.rstrip() + "…"

def is_faith(p):
    txt = p["title"] + " " + " ".join(p.get("tags") or [])
    return bool(FAITH_BASE.search(txt) or FAITH_EXTRA.search(txt))

def money(x):
    return f"{float(x):.2f} {CURRENCY}"

FIELDS = ["id", "item_group_id", "title", "description", "availability", "condition", "price", "sale_price",
          "link", "image_link", "additional_image_link", "brand", "size", "color", "google_product_category",
          "custom_label_0", "product_type"]

def build_rows(products):
    faith, other = [], []
    for p in products:
        (faith if is_faith(p) else other).append(p)
    rows = []
    stats = {"faith_products": len(faith), "other_products": len(other), "no_image_products": 0}
    for p in faith + other:
        label = "faith" if is_faith(p) else "other"
        imlist = [im for im in sorted(p.get("images") or [], key=lambda im: im.get("position", 0)) if im.get("src")]
        # Meta wants images >= 500x500: if an image is smaller, swap in the largest >=500 image of the product when one exists
        big = [im for im in imlist if min(im.get("width") or 0, im.get("height") or 0) >= 500]
        biggest = max(big, key=lambda im: min(im["width"], im["height"])) if big else None
        def fix(im):
            if im and min(im.get("width") or 0, im.get("height") or 0) < 500 and biggest is not None:
                stats["small_image_swapped"] = stats.get("small_image_swapped", 0) + 1
                return biggest
            return im
        fixed = []
        for im in imlist:
            u = (fix(im) or im)["src"]
            if u not in fixed:
                fixed.append(u)
        imgs = fixed
        if not imgs:
            stats["no_image_products"] += 1
        desc = trim(strip_html(p.get("body_html")), 5000) or p["title"]
        opts = [o["name"].strip().lower() for o in p.get("options") or []]
        gpc = gpc_for(p.get("product_type") or "", p["title"])
        for v in p.get("variants") or []:
            ov = {}
            for i, name in enumerate(opts):
                ov[name] = v.get(f"option{i+1}")
            size = ov.get("size") or ""
            color = ov.get("color") or ""
            if color.strip().lower() in ("original", "default title", "default"):
                color = ""
            fi = v.get("featured_image") or (imlist[0] if imlist else None)
            fi = fix(fi)
            main = (fi or {}).get("src") or (imgs[0] if imgs else "")
            if main and min((fi or {}).get("width") or 0, (fi or {}).get("height") or 0) < 500:
                stats["small_main_rows"] = stats.get("small_main_rows", 0) + 1
            more = [u for u in imgs if u != main][:10]
            price = float(v["price"])
            cmp_ = v.get("compare_at_price")
            if cmp_ and float(cmp_) > price:
                price_s, sale_s = money(cmp_), money(price)
            else:
                price_s, sale_s = money(price), ""
            vt = (v.get("title") or "").strip()
            title = p["title"] if vt in ("", "Default Title") else f'{p["title"]} - {vt}'
            rows.append({
                "id": str(v["id"]),
                "item_group_id": str(p["id"]),
                "title": trim(title, 200),
                "description": desc,
                "availability": "in stock" if v.get("available") else "out of stock",
                "condition": "new",
                "price": price_s,
                "sale_price": sale_s,
                "link": f'{STORE}/products/{p["handle"]}?variant={v["id"]}',
                "image_link": main,
                "additional_image_link": ",".join(more),
                "brand": BRAND,
                "size": size,
                "color": color,
                "google_product_category": gpc,
                "custom_label_0": label,
                "product_type": p.get("product_type") or "",
            })
    return rows, stats

def rows_to_csv(rows):
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=FIELDS, quoting=csv.QUOTE_MINIMAL, lineterminator="\n")
    w.writeheader()
    for r in rows:
        w.writerow(r)
    return buf.getvalue()

def validate(rows):
    problems = []
    req = ["id", "title", "description", "availability", "condition", "price", "link", "image_link", "brand"]
    ids = set()
    for r in rows:
        for k in req:
            if not str(r.get(k, "")).strip():
                problems.append(f"empty {k} in id {r.get('id')}")
        if r["id"] in ids:
            problems.append(f"duplicate id {r['id']}")
        ids.add(r["id"])
        if not r["image_link"].startswith("https://"):
            problems.append(f"image not https {r['id']}")
        if not re.match(r"^\d+\.\d{2} [A-Z]{3}$", r["price"]):
            problems.append(f"bad price {r['id']} {r['price']}")
    return problems

def write_csv(rows, path):
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS, quoting=csv.QUOTE_MINIMAL, lineterminator="\n")
        w.writeheader()
        w.writerows(rows)

def generate():
    """In-memory version (returns CSV text)."""
    products = fetch_products()
    rows, stats = build_rows(products)
    problems = validate(rows)
    stats.update(_stats(products, rows, problems))
    return rows_to_csv(rows), stats, problems, products

def _stats(products, rows, problems):
    return {
        "products": len(products),
        "rows": len(rows),
        "faith_rows": sum(1 for r in rows if r["custom_label_0"] == "faith"),
        "other_rows": sum(1 for r in rows if r["custom_label_0"] == "other"),
        "out_of_stock_rows": sum(1 for r in rows if r["availability"] == "out of stock"),
        "sale_rows": sum(1 for r in rows if r["sale_price"]),
        "problems": len(problems),
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }

def generate_to_file(path):
    """Low-memory version: writes the CSV straight to disk. Returns (stats, problems)."""
    products = fetch_products()
    rows, stats = build_rows(products)
    problems = validate(rows)
    write_csv(rows, path)
    stats.update(_stats(products, rows, problems))
    return stats, problems

if __name__ == "__main__":
    out = sys.argv[1] if len(sys.argv) > 1 else "feed.csv"
    t = time.time()
    text, stats, problems, products = generate()
    with open(out, "w", encoding="utf-8", newline="") as f:
        f.write(text)
    with open(out + ".meta.json", "w") as f:
        json.dump(stats, f, indent=1)
    print(json.dumps(stats, indent=1))
    print("seconds", round(time.time() - t, 1))
    for p in problems[:20]:
        print("PROBLEM", p)
