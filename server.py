#!/usr/bin/env python3
"""KOKO Meta shop helper (Henry Smith / Marlow Wear catalog 628321540359012).
  GET /feed.csv   Meta catalog data feed (rebuilt from koko077.com public products.json when older than FEED_TTL_HOURS)
  GET /feed.csv.gz
  GET /checkout?products=<variantId>:<qty>,...&coupon=<code>   302 -> https://koko077.com/cart/<variantId>:<qty>,...[?discount=<code>]
  GET /status     JSON: feed generation time, rows, last error
  GET /healthz    ok
Stdlib only, files on disk (low memory for Render free 512 MB). Read-only against Shopify public storefront JSON; no tokens."""
import gc, gzip, json, os, re, shutil, sys, threading, time, traceback
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlsplit, parse_qs, quote, unquote

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import build_feed

HERE = os.path.dirname(os.path.abspath(__file__))
SNAPSHOT = os.path.join(HERE, "feed_snapshot.csv.gz")
SNAPSHOT_META = os.path.join(HERE, "feed_snapshot.meta.json")
WORK = os.environ.get("FEED_WORK_DIR", "/tmp/koko-meta-feed")
TTL = float(os.environ.get("FEED_TTL_HOURS", "20")) * 3600
STORE = "https://koko077.com"
os.makedirs(WORK, exist_ok=True)

lock = threading.Lock()
state = {"csv": None, "gz": None, "meta": {}, "ts": 0.0, "last_error": None, "refreshing": False}
gen_lock = threading.Lock()

def set_feed(csv_path, gz_path, meta, ts):
    with lock:
        state.update({"csv": csv_path, "gz": gz_path, "meta": meta, "ts": ts})

def gz_file(src, dst):
    with open(src, "rb") as fi, gzip.open(dst, "wb", compresslevel=6) as fo:
        shutil.copyfileobj(fi, fo, 1 << 20)

def load_snapshot():
    try:
        csv_path = os.path.join(WORK, "snapshot.csv")
        with gzip.open(SNAPSHOT, "rb") as fi, open(csv_path, "wb") as fo:
            shutil.copyfileobj(fi, fo, 1 << 20)
        meta = json.load(open(SNAPSHOT_META)) if os.path.exists(SNAPSHOT_META) else {}
        meta = dict(meta, source="snapshot")
        set_feed(csv_path, SNAPSHOT, meta, os.path.getmtime(SNAPSHOT))
        print("snapshot loaded", os.path.getsize(csv_path), flush=True)
    except Exception as e:
        print("no snapshot:", e, flush=True)

def refresh(reason=""):
    if not gen_lock.acquire(blocking=False):
        # another refresh running: wait for it
        with gen_lock:
            return
    try:
        state["refreshing"] = True
        t = time.time()
        tmp = os.path.join(WORK, "feed.new.csv")
        stats, problems = build_feed.generate_to_file(tmp)
        if stats["rows"] < 1000 or problems:
            raise RuntimeError(f"validation failed rows={stats['rows']} problems={problems[:3]}")
        tmpgz = tmp + ".gz"
        gz_file(tmp, tmpgz)
        final = os.path.join(WORK, "feed.live.csv")
        finalgz = final + ".gz"
        os.replace(tmp, final)
        os.replace(tmpgz, finalgz)
        stats = dict(stats, source="live", seconds=round(time.time() - t, 1))
        set_feed(final, finalgz, stats, time.time())
        state["last_error"] = None
        print("refreshed", reason, json.dumps(stats), flush=True)
    except Exception as e:
        state["last_error"] = f"{type(e).__name__}: {e}"
        print("refresh failed", reason, state["last_error"], traceback.format_exc()[-800:], flush=True)
    finally:
        state["refreshing"] = False
        gc.collect()
        gen_lock.release()

def refresher_loop():
    refresh("startup")
    while True:
        time.sleep(3600)
        if time.time() - state["ts"] > TTL:
            refresh("scheduled")

ID_RE = re.compile(r"^\d{5,20}$")

def checkout_target(query):
    qs = parse_qs(query, keep_blank_values=True)
    products = (qs.get("products") or [""])[0]
    products = unquote(products)  # tolerate double-encoding
    items = []
    for entry in products.split(","):
        entry = entry.strip()
        if not entry:
            continue
        if ":" in entry:
            vid, qty = entry.split(":", 1)
        else:
            vid, qty = entry, "1"
        vid, qty = vid.strip(), qty.strip()
        if not ID_RE.match(vid):
            continue
        try:
            q = int(qty)
        except ValueError:
            q = 1
        q = max(1, min(q, 100))
        items.append(f"{vid}:{q}")
    coupon = (qs.get("coupon") or [""])[0].strip()
    passthrough = []
    for k, vals in qs.items():
        if k in ("products", "coupon"):
            continue
        for v in vals:
            passthrough.append(f"{quote(k, safe='')}={quote(v, safe='')}")
    if not items:
        return f"{STORE}/cart" + ("?" + "&".join(passthrough) if passthrough else "")
    url = f"{STORE}/cart/" + ",".join(items)
    params = []
    if coupon:
        params.append("discount=" + quote(coupon, safe=""))
    params += passthrough
    if params:
        url += "?" + "&".join(params)
    return url

class H(BaseHTTPRequestHandler):
    server_version = "koko-meta-feed/1.0"

    def log_message(self, fmt, *args):
        sys.stdout.write("%s %s\n" % (self.address_string(), fmt % args))
        sys.stdout.flush()

    def _send(self, code, body, ctype="text/plain; charset=utf-8", headers=None, head=False):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if not head:
            self.wfile.write(body)

    def _send_file(self, path, ctype, headers, head):
        size = os.path.getsize(path)
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(size))
        for k, v in headers.items():
            self.send_header(k, v)
        self.end_headers()
        if head:
            return
        with open(path, "rb") as f:
            shutil.copyfileobj(f, self.wfile, 1 << 20)

    def do_HEAD(self):
        self.route(head=True)

    def do_GET(self):
        self.route(head=False)

    def route(self, head):
        u = urlsplit(self.path)
        path = u.path.rstrip("/") or "/"
        if path in ("/feed.csv", "/feed.csv.gz", "/feed"):
            stale = time.time() - state["ts"] > TTL
            if state["csv"] is None or (stale and state["meta"].get("source") == "snapshot"):
                # cold start with only the snapshot: rebuild now (about 15-40 s) so Meta gets fresh data
                refresh("request-needs-fresh")
            elif stale and not state["refreshing"]:
                threading.Thread(target=refresh, args=("stale-request",), daemon=True).start()
            if state["csv"] is None:
                return self._send(503, "feed not ready\n", head=head)
            hdr = {"Cache-Control": "public, max-age=3600",
                   "X-Feed-Generated": str(state["meta"].get("generated_at", "")),
                   "X-Feed-Rows": str(state["meta"].get("rows", ""))}
            if path == "/feed.csv.gz" or "gzip" in (self.headers.get("Accept-Encoding") or ""):
                hdr["Content-Encoding"] = "gzip"
                hdr["Vary"] = "Accept-Encoding"
                return self._send_file(state["gz"], "text/csv; charset=utf-8", hdr, head)
            return self._send_file(state["csv"], "text/csv; charset=utf-8", hdr, head)
        if path == "/checkout":
            target = checkout_target(u.query)
            self.send_response(302)
            self.send_header("Location", target)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if path == "/status":
            info = dict(state["meta"])
            info.update({"age_seconds": int(time.time() - state["ts"]) if state["ts"] else None,
                         "last_error": state["last_error"], "refreshing": state["refreshing"],
                         "ttl_hours": TTL / 3600})
            return self._send(200, json.dumps(info, indent=1), "application/json", head=head)
        if path in ("/", "/healthz"):
            return self._send(200, "ok\n", head=head)
        return self._send(404, "not found\n", head=head)

if __name__ == "__main__":
    load_snapshot()
    port = int(os.environ.get("PORT", "10000"))
    srv = ThreadingHTTPServer(("0.0.0.0", port), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    print("listening on", port, flush=True)
    refresher_loop()
