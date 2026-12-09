"""
Daily sports-clip outlier board for Stat Nation (X / Twitter).

  python scripts/build.py                  # live run (needs APIFY_TOKEN env var)
  python scripts/build.py --bootstrap      # first run: pull 7 days
  python scripts/build.py --sample         # fake data, no API calls, for previewing the design
  python scripts/build.py --from-file x.json --group NBA   # rebuild from a saved scrape (testing)

Pipeline: Apify X scrape (one run per sport) -> keep native-video posts -> drop betting/promo/profanity
-> look up each poster's normal views (median of their last ~20 clips)
-> score = views / that normal -> merge into data/history.json -> cache thumbnails -> docs/index.html.
A clip that beats its own account's normal by 50x scores far higher than a big account's big clip.
"""
import argparse
import datetime as dt
import io
import json
import os
import pathlib
import random
import re
import sys
import time
import urllib.request
from email.utils import parsedate_to_datetime

ROOT = pathlib.Path(__file__).resolve().parent.parent
CONFIG = json.loads((ROOT / "config.json").read_text())
HISTORY_PATH = ROOT / "data" / "history.json"
DOCS = ROOT / "docs"
THUMBS = DOCS / "thumbs"
TEMPLATE = ROOT / "templates" / "dashboard.html"
APIFY = "https://api.apify.com/v2"
NOW = dt.datetime.now(dt.timezone.utc)
SC = CONFIG["scoring"]


def log(msg):
    print(f"[build] {msg}", flush=True)


def parse_ts(value):
    if not value:
        return None
    try:
        return dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return parsedate_to_datetime(value)  # X format: "Wed Dec 09 15:31:14 +0000 2026"


# ---------------------------------------------------------------- Apify
def apify_request(method, path, token, body=None, params=None):
    url = f"{APIFY}{path}"
    if params:
        url += "?" + "&".join(f"{k}={v}" for k, v in params.items())
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Authorization", f"Bearer {token}")
    if data:
        req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=120) as resp:
        return json.loads(resp.read())


def get_token():
    token = os.environ.get("APIFY_TOKEN")
    if not token:
        sys.exit("APIFY_TOKEN is not set. Add it as a GitHub repository secret (see README).")
    return token


def fetch_group(group, queries, lookback_days):
    token = get_token()
    cfg = CONFIG["apify"]
    since = (NOW - dt.timedelta(days=lookback_days)).strftime("%Y-%m-%d")
    run_input = {
        "searchTerms": queries,
        "onlyVideo": True,
        "minimumFavorites": cfg["min_faves"],
        "start": since,
        "sort": "Top",
        "tweetLanguage": "en",
        "maxItems": cfg["max_items_per_group"],
    }
    params = {"maxTotalChargeUsd": cfg["max_charge_usd_per_run"]}
    log(f"{group}: starting Apify run (posts since {since})")
    run = apify_request("POST", f"/acts/{cfg['actor']}/runs", token, run_input, params)["data"]
    while run["status"] in ("READY", "RUNNING"):
        time.sleep(10)
        run = apify_request("GET", f"/actor-runs/{run['id']}", token, params={"waitForFinish": 60})["data"]
    if run["status"] != "SUCCEEDED":
        log(f"{group}: Apify run ended with status {run['status']}, skipping this group today")
        return []
    items = apify_request(
        "GET", f"/datasets/{run['defaultDatasetId']}/items", token, params={"clean": "true", "format": "json"}
    )
    log(f"{group}: Apify returned {len(items)} posts")
    return items



def _run_actor(token, run_input, max_charge, label):
    cfg = CONFIG["apify"]
    run = apify_request("POST", f"/acts/{cfg['actor']}/runs", token, run_input,
                        {"maxTotalChargeUsd": max_charge})["data"]
    while run["status"] in ("READY", "RUNNING"):
        time.sleep(10)
        run = apify_request("GET", f"/actor-runs/{run['id']}", token, params={"waitForFinish": 60})["data"]
    if run["status"] != "SUCCEEDED":
        log(f"{label}: Apify run ended with status {run['status']}")
        return []
    return apify_request("GET", f"/datasets/{run['defaultDatasetId']}/items", token,
                         params={"clean": "true", "format": "json"})


def fetch_baselines(history, handles):
    """Each handle's recent video posts -> median views. Cached in history['baselines'] for a week."""
    cfg = CONFIG["apify"]
    store = history.setdefault("baselines", {})
    stale = NOW - dt.timedelta(days=cfg["baseline_refresh_days"])
    need = [h for h in handles
            if h.lower() not in store or parse_ts(store[h.lower()]["at"]) < stale][: cfg["baseline_max_accounts_per_run"]]
    if not need:
        log("Baselines: all accounts already cached")
        return
    token = get_token()
    per = cfg["baseline_posts_per_account"]
    log(f"Baselines: looking up {len(need)} accounts ({per} recent clips each)")
    items = _run_actor(token, {
        "searchTerms": [f"from:{h}" for h in need],
        "onlyVideo": True,
        "sort": "Latest",
        "maxItems": per * len(need),
    }, cfg["baseline_max_charge_usd_per_run"], "baselines")
    by = {}
    for it in items:
        h = ((it.get("author") or {}).get("userName") or "").lower()
        if h and not it.get("isRetweet") and not it.get("isReply") and pick_video(it):
            by.setdefault(h, []).append({"id": str(it.get("id")), "views": it.get("viewCount") or 0,
                                         "at": parse_ts(it.get("createdAt"))})
    got = 0
    for h in need:
        store[h.lower()] = {"at": NOW.isoformat(), "posts": [
            {"id": x["id"], "views": x["views"], "posted": x["at"].isoformat()} for x in by.get(h.lower(), [])
        ]}
        got += bool(by.get(h.lower()))
    log(f"Baselines: got recent clips for {got} of {len(need)} accounts")


def baseline_for(history, post):
    """Median views of the account's other clips (ignoring very fresh ones). None if too few."""
    rec = (history.get("baselines") or {}).get(post["owner"].lower())
    if not rec:
        return None
    mature = NOW - dt.timedelta(hours=SC["baseline_mature_hours"])
    views = sorted(x["views"] for x in rec["posts"] if x["id"] != post["id"] and parse_ts(x["posted"]) <= mature)
    if len(views) < SC["baseline_min_posts"]:
        return None
    mid = len(views) // 2
    return views[mid] if len(views) % 2 else (views[mid - 1] + views[mid]) / 2


# ---------------------------------------------------------------- normalise
SOURCE_RE = re.compile(r"(?:\bvia|h/t|credit|source|📺)\s*:?\s*@?([A-Za-z0-9_]{2,20})", re.I)


def pick_video(item):
    media = (item.get("extendedEntities") or {}).get("media") or []
    for m in media:
        if m.get("type") in ("video", "animated_gif"):
            info = m.get("video_info") or {}
            mp4 = [v for v in info.get("variants", []) if v.get("content_type") == "video/mp4"]
            mp4.sort(key=lambda v: v.get("bitrate", 0))
            ok = [v for v in mp4 if v.get("bitrate", 0) <= 2_500_000] or mp4
            src = ((m.get("additional_media_info") or {}).get("source_user") or {}).get("user_results", {}).get("result") or {}
            sname = (src.get("core") or {}).get("screen_name")
            return {
                "source_user": sname,
                "source_url": (f"https://x.com/{sname}/status/{m['source_status_id_str']}"
                               if sname and m.get("source_status_id_str") else None),
                "source_followers": (src.get("legacy") or {}).get("followers_count"),
                "video": ok[-1]["url"] if ok else None,
                "thumb_url": m.get("media_url_https"),
                "duration": round(info["duration_millis"] / 1000) if info.get("duration_millis") else None,
            }
    return None


def normalise(item, group, stats):
    if not item.get("id") or item.get("isRetweet") or item.get("isReply"):
        stats["skipped_type"] += 1
        return None
    vid = pick_video(item)
    if not vid:
        stats["skipped_type"] += 1
        return None
    author = item.get("author") or {}
    handle = (author.get("userName") or "").lower()
    text = (item.get("fullText") or item.get("text") or "").strip()
    low = text.lower()
    if handle in CONFIG["blocked_handles"] or any(w in low for w in CONFIG["blocked_words"]):
        stats["filtered"] += 1
        return None
    views = item.get("viewCount") or 0
    followers = author.get("followers") or 0
    if views < SC["min_views"]:
        stats["skipped_views"] += 1
        return None
    clean = re.sub(r"https?://\S+", "", text).strip()
    src = SOURCE_RE.search(text)
    return {
        "bio": (author.get("description") or "")[:200],
        "id": str(item["id"]),
        "url": item.get("url") or item.get("twitterUrl") or f"https://x.com/{handle}/status/{item['id']}",
        "owner": author.get("userName") or handle,
        "group": group,
        "posted": parse_ts(item.get("createdAt")).isoformat(),
        "views": views,
        "likes": item.get("likeCount") or 0,
        "reposts": item.get("retweetCount") or 0,
        "replies": item.get("replyCount") or 0,
        "followers": followers,
        "verified": bool(author.get("isBlueVerified") or author.get("isVerified")),
        "text": clean[:300],
        "source": vid["source_user"] or (src.group(1) if src else None),
        "source_url": vid["source_url"],
        "source_followers": vid["source_followers"],
        "video": vid["video"],
        "duration": vid["duration"],
        "image": vid["thumb_url"],
        "last_seen": NOW.isoformat(),
    }



def classify_sport(p):
    """Which of our sports (NFL / NBA / College football) is this clip about? None = drop it."""
    src = (p.get("source") or "").lower()
    if src in CONFIG.get("sports_sources", {}):
        return CONFIG["sports_sources"][src]
    blob = f" {p.get('text', '')} {p.get('bio', '')} {src} ".lower()
    for group, terms in CONFIG.get("sports_terms", {}).items():
        for t in terms:
            if re.search(r"(?<![a-z0-9])" + re.escape(t) + r"(?![a-z0-9])", blob):
                return group
    return None


def fetch_discovery(days):
    cfg, disc = CONFIG["apify"], CONFIG["discovery"]
    token = get_token()
    since = (NOW - dt.timedelta(days=days)).strftime("%Y-%m-%d")
    log(f"Discovery: viral video from any account since {since} (cap {disc['max_items']} posts)")
    items = _run_actor(token, {
        "searchTerms": [disc["query"]], "sort": "Top", "start": since, "maxItems": disc["max_items"],
    }, disc["max_charge_usd_per_run"], "discovery")
    log(f"Discovery: Apify returned {len(items)} posts")
    return items


# ---------------------------------------------------------------- history + scoring
def load_history():
    if HISTORY_PATH.exists():
        return json.loads(HISTORY_PATH.read_text())
    return {"posts": {}, "runs": []}


def merge(history, fresh):
    for p in fresh:
        history["posts"][p["id"]] = {**history["posts"].get(p["id"], {}), **p}
    cutoff = NOW - dt.timedelta(days=SC["keep_days"])
    history["posts"] = {i: p for i, p in history["posts"].items() if parse_ts(p["posted"]) >= cutoff}
    return history


def is_broadcast(p):
    """True when the clip looks like league/network broadcast footage: posted by or sourced from a league,
    network or team-broadcast account, or credited with a TV icon / network handle in the text."""
    handles = set(CONFIG.get("broadcast_handles", []))
    if (p.get("owner") or "").lower() in handles or (p.get("source") or "").lower() in handles:
        return True
    if (p.get("followers") or 0) >= SC.get("broadcast_min_followers", 1_000_000):  # big official / media account
        return True
    text = p.get("text") or ""
    if "\U0001F4FA" in text:  # TV emoji credit line, e.g. "📺 @NBAonPrime"
        return True
    mentioned = {m.lower() for m in re.findall(r"@([A-Za-z0-9_]{2,20})", text)}
    return bool(mentioned & handles)


def score_posts(history):
    out = []
    start = NOW - dt.timedelta(days=7)
    for p in history["posts"].values():
        posted = parse_ts(p["posted"])
        if posted < start:
            continue
        age_h = max((NOW - posted).total_seconds() / 3600, 0.5)
        base = baseline_for(history, p)
        basis = "own"
        if base is None:  # not enough history for this account: rough guess from followers, labelled "est."
            base, basis = p["followers"] * SC["followers_to_views_guess"], "est"
        base = max(base, SC["baseline_floor_views"])
        score = p["views"] / base
        # speed: views so far vs the views a normal post has collected by the same age (normal day-one = the median)
        speed = (p["views"] / min(age_h, 24)) / (base / 24)
        out.append({
            **p,
            "baseline": round(base),
            "basis": basis,
            "score": round(score, 1),
            "speed": round(speed, 1),
            "per_hour": round(p["views"] / age_h),
            "check": p["followers"] < SC["small_account_flag"],
            "broadcast": is_broadcast(p),
        })
    return out


# ---------------------------------------------------------------- thumbnails
def _download_thumb(url, target):
    from PIL import Image

    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        data = resp.read()
    img = Image.open(io.BytesIO(data)).convert("RGB")
    img.thumbnail((360, 640))
    img.save(target, "JPEG", quality=78, optimize=True)


def cache_thumbnails(posts, budget_seconds=240, workers=16):
    from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED

    THUMBS.mkdir(parents=True, exist_ok=True)
    keep = {f"{p['id']}.jpg" for p in posts}
    todo = [p for p in sorted(posts, key=lambda p: p["score"], reverse=True)
            if p.get("image") and not (THUMBS / f"{p['id']}.jpg").exists()]
    log(f"Downloading {len(todo)} thumbnails ({len(posts) - len(todo)} already cached)")
    started, done, failed = time.time(), 0, 0
    pool = ThreadPoolExecutor(max_workers=workers)
    pending = {pool.submit(_download_thumb, p["image"], THUMBS / f"{p['id']}.jpg"): p for p in todo}
    while pending:
        remaining = budget_seconds - (time.time() - started)
        if remaining <= 0:
            log(f"Thumbnail time budget reached, {len(pending)} left for tomorrow")
            break
        finished, _ = wait(pending, timeout=min(remaining, 30), return_when=FIRST_COMPLETED)
        for f in finished:
            pending.pop(f)
            failed += bool(f.exception())
            done += not f.exception()
    pool.shutdown(wait=False, cancel_futures=True)
    log(f"Thumbnails finished: {done} saved, {failed} failed")
    for p in posts:
        target = THUMBS / f"{p['id']}.jpg"
        p["thumb"] = f"thumbs/{target.name}" if target.exists() else None
        p.pop("image", None)
    for f in THUMBS.glob("*.jpg"):
        if f.name not in keep:
            f.unlink()


# ---------------------------------------------------------------- sample data
def sample_posts():
    rng = random.Random(11)
    caps = ["Wemby with the poster slam", "TJ Watt falls off mid-sack", "Iconic walk-off in the CFP",
            "Worst throw you'll see this year", "Coach was locked in", "Mic'd up moment nobody saw",
            "Kickoff return that shouldn't happen", "Bench celebration goes viral"]
    groups = list(CONFIG["groups"])
    posts = []
    for i in range(70):
        followers = rng.choice([6, 111, 900, 3400, 9800, 28000, 90000, 400000, 3_000_000])
        views = int(rng.randint(60_000, 900_000) * (1 + (followers > 1e6) * 3))
        posts.append({
            "id": f"S{i}", "url": "https://x.com/", "owner": f"sample_{i}", "group": rng.choice(groups),
            "posted": (NOW - dt.timedelta(hours=rng.uniform(1, 160))).isoformat(),
            "views": views, "likes": int(views * rng.uniform(0.008, 0.04)), "reposts": int(views * 0.002),
            "replies": 30, "followers": followers, "verified": False, "text": rng.choice(caps),
            "source": rng.choice([None, "NBA", "NBCSports"]), "video": None, "duration": rng.randint(6, 40),
            "image": None, "last_seen": NOW.isoformat(),
        })
    return posts


# ---------------------------------------------------------------- render
def render(posts, info):
    payload = {
        "title": CONFIG["dashboard_title"],
        "generated": NOW.isoformat(),
        "sample": info.get("sample", False),
        "groups": list(CONFIG["groups"].keys()),
        "min_views": SC["min_views"],
        "filtered": info.get("filtered", 0),
        "posts": posts,
    }
    html = TEMPLATE.read_text().replace("/*__DATA__*/null", json.dumps(payload, separators=(",", ":")))
    DOCS.mkdir(exist_ok=True)
    (DOCS / "index.html").write_text(html)
    (DOCS / ".nojekyll").write_text("")
    log(f"Wrote docs/index.html with {len(posts)} clips from the last 7 days")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--bootstrap", action="store_true")
    ap.add_argument("--sample", action="store_true")
    ap.add_argument("--from-file", default="", help="JSON list of scraped posts (testing)")
    ap.add_argument("--group", default="NBA", help="group label to use with --from-file")
    args = ap.parse_args()

    if args.sample:
        posts = sample_posts()
        history = {"posts": {p["id"]: p for p in posts}, "runs": [], "baselines": {}}
        rng = random.Random(5)
        for p in posts:
            typ = max(2000, int(p["followers"] * rng.uniform(0.2, 3)))
            history["baselines"][p["owner"].lower()] = {"at": NOW.isoformat(), "posts": [
                {"id": f"b{p['id']}_{k}", "views": int(typ * rng.uniform(0.3, 2.2)),
                 "posted": (NOW - dt.timedelta(days=2 + k)).isoformat()} for k in range(12)]}
        scored = score_posts(history)
        for p in scored:
            p["thumb"] = None
            p.pop("image", None)
        render(scored, {"sample": True})
        return

    stats = {"skipped_type": 0, "skipped_views": 0, "filtered": 0}
    first = args.bootstrap or not HISTORY_PATH.exists()
    days = CONFIG["apify"]["bootstrap_lookback_days"] if first else CONFIG["apify"]["daily_lookback_days"]
    fresh, raw_total = [], 0
    if args.from_file:
        raw = json.loads(pathlib.Path(args.from_file).read_text())
        raw_total = len(raw)
        fresh = [p for p in (normalise(i, args.group, stats) for i in raw) if p]
    else:
        for group, queries in CONFIG["groups"].items():
            raw = fetch_group(group, queries, days)
            raw_total += len(raw)
            fresh += [p for p in (normalise(i, group, stats) for i in raw) if p]
    if CONFIG.get("discovery", {}).get("enabled") and not args.from_file:
        raw = fetch_discovery(min(days, 3))
        raw_total += len(raw)
        found = [p for p in (normalise(i, None, stats) for i in raw) if p]
        stats["not_our_sports"] = 0
        for p in found:
            p["group"] = classify_sport(p)
            if p["group"]:
                fresh.append(p)
            else:
                stats["not_our_sports"] += 1
        log(f"Discovery: {len(found)} viral clips passed the basic filters, "
            f"{len(found) - stats['not_our_sports']} are NFL/NBA/college football, {stats['not_our_sports']} are not")
    log(f"Kept {len(fresh)} of {raw_total} posts "
        f"(not a clip: {stats['skipped_type']}, under {SC['min_views']} views: {stats['skipped_views']}, "
        f"betting/promo/profanity removed: {stats['filtered']})")

    history = merge(load_history(), fresh)
    if not args.from_file:
        window = NOW - dt.timedelta(days=7)
        cands = sorted((p for p in history["posts"].values() if parse_ts(p["posted"]) >= window),
                       key=lambda p: p["views"], reverse=True)
        handles = list(dict.fromkeys(p["owner"] for p in cands))
        fetch_baselines(history, handles)
        keep = {p["owner"].lower() for p in history["posts"].values()}
        history["baselines"] = {h: v for h, v in history.get("baselines", {}).items() if h in keep}
    history["runs"] = (history.get("runs", []) + [{
        "at": NOW.isoformat(), "lookback_days": days, "raw_items": raw_total, "kept": len(fresh), **stats,
    }])[-60:]
    HISTORY_PATH.parent.mkdir(exist_ok=True)
    HISTORY_PATH.write_text(json.dumps(history, indent=1))

    scored = score_posts(history)
    cache_thumbnails(scored)
    render(scored, {"filtered": stats["filtered"]})


if __name__ == "__main__":
    main()
    sys.stdout.flush()
    os._exit(0)
