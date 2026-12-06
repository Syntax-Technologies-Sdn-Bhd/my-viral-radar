#!/usr/bin/env python3
"""
Viral Content Sync — Supabase edition
--------------------------------------
Scrapes one tracker's competitors via Apify (profiles for follower counts,
then recent posts), keeps the standout posts, and UPSERTS into the Supabase
`posts` table.

A post is kept when it clears a small noise floor AND passes ANY of three
tests (OR, not AND -- the old AND rule starved small and large accounts
alike):
  1. engagement rate  >= MIN_ER
  2. comments         >= MIN_COMMENTS
  3. engagements      >= OUTLIER_X x that account's OWN median engagements
     (median taken over the posts scraped this run -- a real baseline, so a
     5k-follower account is judged against itself, not against a 300k one)
On top of that, every account always contributes its TOP_N_PER_COMP best
posts, so a quiet week still fills the dashboard instead of showing zero.

Widening the filter costs NOTHING extra on Apify: the scrape already pulls
every post, the filter only decides what gets stored.

Upsert notes: existing posts get their metrics/video URL refreshed (fresh
CDN links let previously skipped videos transcribe); status / transcript /
ai_breakdown are never in the payload, so worked rows are never clobbered.
engagement_rate and viral_score are generated columns — never written.

Trackers:
  IG  -- Instagram. competitors.username = IG handle.
  FB  -- Facebook pages (apify/facebook-posts-scraper + facebook-pages-scraper
         for follower counts). competitors.username = page URL.
  XHS -- 小红书 (zen-studio/rednote-user-profile-scraper, one call returns the
         profile with fans + recent notes). competitors.username = profile URL.
posts.competitor is always comp_key(username), the same key
generate_dashboard.py uses to match posts to the competitors table.

Env (required): TRACKER ("IG", "FB" or "XHS"), APIFY_TOKEN, SUPABASE_URL,
                SUPABASE_SERVICE_ROLE_KEY
Env (tuning, all optional -- set as GitHub Actions *Variables*):
     MIN_ER (0.02)  MIN_COMMENTS (15)  MIN_ENGAGE (20)  OUTLIER_X (1.5)
     TOP_N_PER_COMP (3)  MAX_PER_COMP (15)  DAYS_BACK (60)
     RESULTS_LIMIT (50)  MAX_ROWS (2500)
     FB_RESULTS_LIMIT (10)  XHS_RESULTS_LIMIT (10)   -- posts per account, costs $
"""

import json
import os
import re
import statistics
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

TRACKER = (os.environ.get("TRACKER") or "AI").strip().upper()
SUPABASE_URL = (os.environ.get("SUPABASE_URL") or "").rstrip("/")

POLL_INTERVAL = 30
POLL_TIMEOUT = 900
PROTECTED = ("拍摄中", "已处理")


def _envf(name, default):
    try:
        return float(os.environ.get(name) or default)
    except ValueError:
        return float(default)


def _envi(name, default):
    try:
        return int(float(os.environ.get(name) or default))
    except ValueError:
        return int(default)


# --- tuning knobs (GitHub Actions Variables; defaults are the loose set) ---
MIN_ER         = _envf("MIN_ER", 0.02)        # 2% engagement rate
MIN_COMMENTS   = _envi("MIN_COMMENTS", 15)    # absolute comment count
MIN_ENGAGE     = _envi("MIN_ENGAGE", 20)      # noise floor: likes+comments
OUTLIER_X      = _envf("OUTLIER_X", 1.5)      # x the account's own median
TOP_N_PER_COMP = _envi("TOP_N_PER_COMP", 3)   # always keep each account's best N
MAX_PER_COMP   = _envi("MAX_PER_COMP", 15)    # cap per account, so one big
                                              # account cannot flood the board
DAYS_BACK      = _envi("DAYS_BACK", 60)       # lookback window (free volume)
RESULTS_LIMIT  = _envi("RESULTS_LIMIT", 50)   # posts scraped per account (costs $)
MAX_ROWS       = _envi("MAX_ROWS", 2500)      # dashboard payload cap
# FB / 小红书 bill per post with no free date filter, so they pull fewer per
# account than IG and the DAYS_BACK window is applied here after the scrape.
FB_RESULTS_LIMIT  = _envi("FB_RESULTS_LIMIT", 10)
XHS_RESULTS_LIMIT = _envi("XHS_RESULTS_LIMIT", 10)

FB_POSTS_ACTOR = "apify~facebook-posts-scraper"
FB_PAGES_ACTOR = "apify~facebook-pages-scraper"
XHS_ACTOR      = "zen-studio~rednote-user-profile-scraper"


# ---------------------------------------------------------------------------
# HTTP helpers
# ---------------------------------------------------------------------------


def _request(url, method="GET", data=None, headers=None, timeout=60):
    hdrs = headers or {}
    body = None
    if data is not None:
        body = json.dumps(data).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=body, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            try:
                return json.loads(raw)
            except (json.JSONDecodeError, ValueError):
                return raw
    except urllib.error.HTTPError as exc:
        # 仓库是公开的,log 里绝不能出现 token(先遮掉,再截断)
        hide = lambda s: re.sub(r"(token=)[^&\s\"']+|apify_api_\w+",
                                lambda m: (m.group(1) or "") + "***", s)
        print(f"  HTTP {exc.code} for {method} {hide(url)[:100]}")
        print(f"  Response: {hide(exc.read().decode('utf-8', errors='replace'))[:400]}")
        raise


def sb(path, method="GET", data=None, prefer=None):
    key = os.environ["SUPABASE_SERVICE_ROLE_KEY"]
    headers = {"apikey": key}  # new-style keys are not JWTs: apikey header only
    if prefer:
        headers["Prefer"] = prefer
    return _request(f"{SUPABASE_URL}/rest/v1/{path}", method, data, headers, 60)


# ---------------------------------------------------------------------------
# Competitors (self-service list in Supabase)
# ---------------------------------------------------------------------------


def comp_key(name):
    """One stable lowercase key per account, whatever form it was typed in.
    Must stay identical to _handle() in generate_dashboard.py.
      IG : '@Nike' / instagram.com/nike/        -> 'nike'
      FB : facebook.com/SQLEstream/             -> 'sqlestream'
           facebook.com/profile.php?id=123      -> '123'
      XHS: xiaohongshu.com/user/profile/<hex>   -> '<hex>'
    """
    n = (name or "").strip()
    low = n.lower()
    if "facebook.com" in low:
        u = urllib.parse.urlparse(n if "//" in n else "https://" + n)
        parts = [p for p in u.path.split("/") if p]
        if parts and parts[0] == "profile.php":
            return (urllib.parse.parse_qs(u.query).get("id") or [""])[0]
        return parts[0].lower() if parts else ""
    if "xiaohongshu.com" in low or "rednote.com" in low:
        parts = [p for p in urllib.parse.urlparse(n if "//" in n else "https://" + n).path.split("/") if p]
        if "profile" in parts and parts.index("profile") + 1 < len(parts):
            return parts[parts.index("profile") + 1].lower()
        return ""
    if "instagram.com" in low:
        parts = [p for p in urllib.parse.urlparse(n).path.split("/") if p]
        if not parts or parts[0] in ("p", "reel", "reels", "stories", "tv"):
            return ""
        n = parts[0]
    return n.lstrip("@").strip().lower()


def fetch_competitor_urls():
    """FB / XHS: the scrapers want full URLs; returns {key: url}."""
    rows = sb(f"competitors?select=username&tracker=eq.{TRACKER}&active=is.true")
    out = {}
    for r in rows:
        raw = (r.get("username") or "").strip()
        key = comp_key(raw)
        if not key:
            print(f"  WARNING: cannot read an account from: {raw[:80]}")
            continue
        if TRACKER == "FB" and "facebook.com" not in raw.lower():
            raw = f"https://www.facebook.com/{raw.lstrip('@')}"
        if TRACKER == "XHS" and "//" not in raw:
            raw = f"https://www.xiaohongshu.com/user/profile/{raw}"
        out[key] = raw
    return out


def fetch_competitors():
    rows = sb(f"competitors?select=username&tracker=eq.{TRACKER}&active=is.true")
    names = []
    for r in rows:
        n = (r.get("username") or "").strip()
        if "instagram.com" in n:
            parts = [p for p in urllib.parse.urlparse(n).path.split("/") if p]
            if not parts or parts[0] in ("p", "reel", "reels", "stories", "tv"):
                print(f"  WARNING: skipping non-profile link: {n[:60]}")
                continue
            n = parts[0]
        n = n.lstrip("@").strip()
        if n:
            names.append(n)
    return names


def suggest_competitors(profile_items):
    """Rolling shortlist: replace last week's un-adopted suggestions with
    this week's most frequent unseen related profiles."""
    existing = {(r.get("username") or "").lower().lstrip("@")
                for r in sb("competitors?select=username")}
    counts = {}
    for prof in profile_items:
        for rp in (prof.get("relatedProfiles") or []):
            u = (rp.get("username") or "").strip().lower()
            if u and u not in existing:
                counts[u] = counts.get(u, 0) + 1
    top = sorted(counts.items(), key=lambda x: -x[1])[:8]
    if not top:
        print("[Suggest] no new related profiles this run")
        return
    # clear old un-adopted suggestions for this tracker
    pat = urllib.parse.quote("系统推荐*")
    sb(f"competitors?tracker=eq.{TRACKER}&active=is.false&notes=like.{pat}",
       method="DELETE", prefer="return=minimal")
    today = datetime.now(timezone.utc).date().isoformat()
    sb("competitors", method="POST", prefer="return=minimal", data=[
        {"username": u, "tracker": TRACKER, "active": False,
         "notes": f"系统推荐 {today}(相关度 {n})— 觉得好就把 active 打勾"}
        for u, n in top
    ])
    print(f"[Suggest] refreshed shortlist: {', '.join(u for u, _ in top)}")


# ---------------------------------------------------------------------------
# Apify
# ---------------------------------------------------------------------------


def run_actor(token, actor_id, actor_input, label):
    print(f"[{label}] {actor_id}...")
    result = _request(f"https://api.apify.com/v2/acts/{actor_id}/runs?token={token}",
                      "POST", actor_input, timeout=120)
    run_id = result["data"]["id"]
    print(f"  run {run_id}")
    deadline = time.time() + POLL_TIMEOUT
    while time.time() < deadline:
        time.sleep(POLL_INTERVAL)
        st = _request(f"https://api.apify.com/v2/actor-runs/{run_id}?token={token}",
                      timeout=30)["data"]
        print(f"  {st['status']}")
        if st["status"] == "SUCCEEDED":
            items = _request(
                f"https://api.apify.com/v2/datasets/{st['defaultDatasetId']}/items"
                f"?token={token}&clean=true", timeout=120)
            return items if isinstance(items, list) else []
        if st["status"] in ("FAILED", "ABORTED", "TIMED-OUT"):
            raise RuntimeError(f"Apify run ended: {st['status']}")
    # abort so a run nobody will fetch stops billing
    try:
        _request(f"https://api.apify.com/v2/actor-runs/{run_id}/abort?token={token}",
                 "POST", timeout=30)
        print(f"  aborted {run_id} to stop billing")
    except Exception as exc:
        print(f"  WARNING: could not abort {run_id}: {exc}")
    raise TimeoutError(f"run {run_id} exceeded {POLL_TIMEOUT}s — fewer competitors "
                       f"or a higher POLL_TIMEOUT needed")


# ---------------------------------------------------------------------------
# Transform
# ---------------------------------------------------------------------------


def parse_date(v):
    if isinstance(v, (int, float)):
        return datetime.fromtimestamp(v, tz=timezone.utc).date().isoformat()
    if isinstance(v, str):
        try:
            return datetime.fromisoformat(v.replace("Z", "+00:00")).date().isoformat()
        except ValueError:
            pass
    return None


def post_type(p):
    m = {"Image": "Image", "Video": "Video", "Sidecar": "Carousel", "Reel": "Reel"}
    return m.get((p.get("type") or "").strip(),
                 "Video" if p.get("isVideo") else "Image")


def _rec(row, likes, comments, fol):
    """Wrap a posts-table row with the numbers the selection step needs."""
    return {
        "row": row,
        "eng": likes + comments,
        "er": (likes + comments) / fol,
        "comments": comments,
        # same weighting the dashboard sorts by, so "top N" means the same thing
        "score": (likes + comments * 3) / fol * 100,
    }


def _recent(date_iso, today):
    if not date_iso:
        return True
    try:
        return (datetime.fromisoformat(today) - datetime.fromisoformat(date_iso)).days <= DAYS_BACK
    except ValueError:
        return True


def fb_records(posts, followers_map, url_keys, today):
    """apify/facebook-posts-scraper items -> {key: [rec]}."""
    by_comp, nofol, broken, old = {}, 0, 0, 0
    for p in posts:
        pid = str(p.get("postId") or "").strip()
        if p.get("error") or not pid:
            broken += 1
            continue
        key = comp_key(p.get("facebookUrl") or "")
        if key not in url_keys:
            key = (p.get("pageName") or "").lower() or key
        fol = followers_map.get(key, 0)
        if not fol:
            nofol += 1
            continue
        date = parse_date(p.get("timestamp") or p.get("time"))
        if not _recent(date, today):
            old += 1
            continue
        likes = int(p.get("likes") or p.get("topReactionsCount") or 0)
        comments = int(p.get("comments") or 0)
        media = p.get("media") or []
        is_video = bool(p.get("isVideo")) or any(
            (m.get("__typename") or "") == "Video" for m in media if isinstance(m, dict))
        pt = "Video" if is_video else ("Carousel" if len(media) > 1 else "Image")
        thumb = next((m.get("thumbnail") for m in media if isinstance(m, dict) and m.get("thumbnail")), None)
        text = p.get("text") or ""
        tags = [w.lstrip("#") for w in text.split() if w.startswith("#") and len(w) > 2]
        row = {
            "post_id": f"fb_{pid}",
            "tracker": TRACKER,
            "competitor": key,
            "caption": text[:5000],
            "post_type": pt,
            "likes": likes,
            "comments": comments,
            "followers": fol,
            "post_date": date,
            "post_url": p.get("url") or f"https://www.facebook.com/{pid}",
            "thumbnail_url": thumb,
            "video_url": None,  # FB video files are not exposed; analysis uses the caption
            "hashtags": ", ".join(tags),
            "is_video": is_video,
            "last_synced": today,
        }
        by_comp.setdefault(key, []).append(_rec(row, likes, comments, fol))
    if old:
        print(f"  {old} posts older than {DAYS_BACK} days skipped")
    return by_comp, nofol, broken


def xhs_note_url(nid, note):
    """小红书 404s a bare /explore/<id> link (error 300031); it needs the note's
    xsec_token. Use it when the scraper returns one."""
    tok = note.get("xsec_token") or (note.get("user") or {}).get("xsec_token") or ""
    url = f"https://www.xiaohongshu.com/explore/{nid}"
    if tok:
        url += "?xsec_token=" + urllib.parse.quote(tok, safe="") + "&xsec_source=pc_user"
    return url


def xhs_records(items, today):
    """zen-studio/rednote-user-profile-scraper rows -> {key: [rec]}.
    One row = {profile, notes[]}; large profiles may span several rows."""
    by_comp, nofol, broken, old = {}, 0, 0, 0
    seen = set()
    for it in items:
        prof = it.get("profile") or {}
        key = (it.get("_user_id") or prof.get("userid") or "").lower()
        fol = int(prof.get("fans") or 0)
        for n in it.get("notes") or []:
            nid = str(n.get("id") or "").strip()
            if not nid or not key:
                broken += 1
                continue
            if nid in seen:
                continue
            seen.add(nid)
            if not fol:
                nofol += 1
                continue
            date = parse_date(n.get("create_time"))
            if not _recent(date, today):
                old += 1
                continue
            likes = int(n.get("likes") or 0)
            comments = int(n.get("comments_count") or 0)
            desc = n.get("desc") or n.get("display_title") or n.get("title") or ""
            title = (n.get("title") or "").strip()
            caption = (title + "\n" + desc) if title and title not in desc else desc
            tags = [t.strip() for t in re.findall(r"#([^#\[\s]+)", desc)]
            imgs = n.get("images_list") or []
            is_video = (n.get("type") or "") == "video"
            row = {
                "post_id": f"xhs_{nid}",
                "tracker": TRACKER,
                "competitor": key,
                "caption": caption.replace("[话题]#", "")[:5000],
                "post_type": "Video" if is_video else ("Carousel" if len(imgs) > 1 else "Image"),
                "likes": likes,
                "comments": comments,
                "followers": fol,
                "post_date": date,
                "post_url": xhs_note_url(nid, n),
                "thumbnail_url": ((imgs[0].get("url") or "").replace("format/heif", "format/webp") or None
                                  if imgs and isinstance(imgs[0], dict) else None),
                "video_url": None,  # 小红书 video files need signed headers; analysis uses the caption
                "hashtags": ", ".join(dict.fromkeys(tags)),
                "is_video": is_video,
                "last_synced": today,
            }
            by_comp.setdefault(key, []).append(_rec(row, likes, comments, fol))
    if old:
        print(f"  {old} notes older than {DAYS_BACK} days skipped")
    return by_comp, nofol, broken


def to_rows(posts, followers_map, today):
    """Instagram: group the scrape by account, then select()."""
    by_comp, nofol, broken = {}, 0, 0
    for p in posts:
        if p.get("error") or not p.get("shortCode"):
            broken += 1
            continue
        u = (p.get("ownerUsername") or (p.get("owner") or {}).get("username") or "")
        u = u.lower().strip()
        fol = followers_map.get(u, 0)
        if not fol:
            nofol += 1
            continue
        likes = int(p.get("likesCount") or p.get("likes") or 0)
        comments = int(p.get("commentsCount") or p.get("comments") or 0)
        pt = post_type(p)
        tags = p.get("hashtags") or []
        by_comp.setdefault(u, []).append({
            "row": {
                "post_id": p["shortCode"],
                "tracker": TRACKER,
                "competitor": u,
                "caption": (p.get("caption") or "")[:5000],
                "post_type": pt,
                "likes": likes,
                "comments": comments,
                "followers": fol,
                "post_date": parse_date(p.get("timestamp")),
                "post_url": f"https://www.instagram.com/p/{p['shortCode']}/",
                "thumbnail_url": p.get("displayUrl") or p.get("imageUrl") or None,
                "video_url": p.get("videoUrl") or None,
                "hashtags": ", ".join(tags) if isinstance(tags, list) else str(tags),
                "is_video": bool(p.get("isVideo") or pt in ("Video", "Reel")),
                "last_synced": today,
            },
            "eng": likes + comments,
            "er": (likes + comments) / fol,
            "comments": comments,
            # same weighting the dashboard sorts by, so "top N" means the same thing
            "score": (likes + comments * 3) / fol * 100,
        })
    return select(by_comp, nofol, broken)


def select(by_comp, nofol, broken):
    """Judge each account against ITSELF and guarantee every account
    contributes its best few posts."""
    rows, below_total, rescued_total = [], 0, 0
    print(f"  {'账号':<24}{'抓到':>5}{'入选':>5}{'补位':>5}  基准/中位互动")
    for u in sorted(by_comp):
        recs = by_comp[u]
        engs = [r["eng"] for r in recs]
        med = statistics.median(engs) if len(engs) >= 3 else 0
        keep_ids, kept = set(), []
        for r in recs:
            if r["eng"] < MIN_ENGAGE:
                continue
            if (r["er"] >= MIN_ER
                    or r["comments"] >= MIN_COMMENTS
                    or (med > 0 and r["eng"] >= OUTLIER_X * med)):
                keep_ids.add(r["row"]["post_id"])
                kept.append(r)
        passed = len(kept)
        # safety net: a quiet account still contributes its best posts
        rescued = 0
        if passed < TOP_N_PER_COMP:
            for r in sorted(recs, key=lambda r: -r["score"]):
                if r["row"]["post_id"] in keep_ids:
                    continue
                keep_ids.add(r["row"]["post_id"])
                kept.append(r)
                rescued += 1
                if len(kept) >= TOP_N_PER_COMP:
                    break
        # cap: keep the best MAX_PER_COMP so one large account cannot flood
        capped = 0
        if len(kept) > MAX_PER_COMP:
            kept.sort(key=lambda r: -r["score"])
            capped = len(kept) - MAX_PER_COMP
            kept = kept[:MAX_PER_COMP]
        below_total += len(recs) - passed
        rescued_total += rescued
        rows.extend(r["row"] for r in kept)
        note = f" · 超额截掉 {capped}" if capped else ""
        print(f"  @{u:<23}{len(recs):>5}{len(kept):>5}{rescued:>5}  "
              f"中位 {int(med)} 互动 · {recs[0]['row']['followers']:,} 粉{note}")

    print(f"  ── 合计 {len(rows)} 条入库 "
          f"({len(rows) - rescued_total} 达标 + {rescued_total} 补位) | "
          f"{below_total} 条未达标 | {nofol} 条缺粉丝数 | {broken} 条抓取失败")
    if len(rows) < 20:
        print("  提示: 内容偏少。到仓库 Settings → Variables 调松阈值，例如")
        print("        MIN_ER=0.01  MIN_COMMENTS=8  OUTLIER_X=1.2  TOP_N_PER_COMP=5")
        print("        想要每个账号更多条 → 调大 MAX_PER_COMP")
        print("        或在 Supabase 的 competitors 表多加几个竞对账号。")
    return rows


# ---------------------------------------------------------------------------
# Cleanup (dashboard weight, not Supabase limits — free tier holds 500MB)
# ---------------------------------------------------------------------------


def cleanup():
    rows = sb("posts?select=post_id,status,last_synced&order=last_synced.asc.nullsfirst")
    if len(rows) <= MAX_ROWS:
        print(f"[Cleanup] {len(rows)} rows <= {MAX_ROWS}, nothing removed")
        return
    overflow = len(rows) - MAX_ROWS
    victims = [r["post_id"] for r in rows if r.get("status") not in PROTECTED][:overflow]
    if not victims:
        print(f"[Cleanup] WARNING: {overflow} over cap but all rows carry work")
        return
    for i in range(0, len(victims), 100):
        chunk = ",".join(victims[i:i+100])  # IG shortcodes are URL-safe
        sb(f"posts?post_id=in.({chunk})",
           method="DELETE", prefer="return=minimal")
    print(f"[Cleanup] removed {len(victims)} oldest unworked rows")


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


def main():
    token = (os.environ.get("APIFY_TOKEN") or "").strip()
    if not token or not SUPABASE_URL or not os.environ.get("SUPABASE_SERVICE_ROLE_KEY"):
        print("ERROR: APIFY_TOKEN / SUPABASE_URL / SUPABASE_SERVICE_ROLE_KEY required")
        sys.exit(1)

    today = datetime.now(timezone.utc).date().isoformat()
    if TRACKER in ("FB", "XHS"):
        urls = fetch_competitor_urls()
        if not urls:
            print(f"No active {TRACKER} competitors in Supabase — nothing to do.")
            return
        print(f"[{TRACKER}] {len(urls)} accounts: {', '.join(list(urls)[:8])}"
              + (" ..." if len(urls) > 8 else ""))
        if TRACKER == "FB":
            rows = scrape_fb(token, urls, today)
        else:
            rows = scrape_xhs(token, urls, today)
        write_rows(rows, today)
        return

    names = fetch_competitors()
    if not names:
        print(f"No active {TRACKER} competitors in Supabase — nothing to do.")
        return
    print(f"[{TRACKER}] {len(names)} competitors: {', '.join(names[:8])}"
          + (" ..." if len(names) > 8 else ""))
    print(f"  filter: ER>={MIN_ER:.1%} OR comments>={MIN_COMMENTS} OR "
          f"engagements>={OUTLIER_X}x own median | floor {MIN_ENGAGE} | "
          f"keep {TOP_N_PER_COMP}-{MAX_PER_COMP} per account")

    profiles = run_actor(token, "apify~instagram-profile-scraper",
                         {"usernames": names}, "Step 1 profiles")
    followers = {}

    def take(items):
        for pr in items:
            u = (pr.get("username") or "").lower().strip()
            c = pr.get("followersCount") or pr.get("followers") or 0
            if u and c:
                followers[u] = int(c)

    take(profiles)
    # Apify sometimes scrapes a profile but times out saving it ("Failed to
    # save results to the dataset"). Without followers every post of that
    # account is dropped, so ask once more for just the missing ones.
    missing = [n for n in names if n.lower() not in followers]
    if missing:
        print(f"  no followers for {', '.join(missing)} - retrying once")
        try:
            retry = run_actor(token, "apify~instagram-profile-scraper",
                              {"usernames": missing}, "Step 1b profiles retry")
            take(retry)
            profiles = profiles + retry
        except Exception as exc:
            print(f"  retry failed ({exc})")
    still = [n for n in names if n.lower() not in followers]
    print(f"  followers for {len(followers)}/{len(names)}"
          + (f" | still missing: {', '.join(still)}" if still else ""))

    try:
        suggest_competitors(profiles)
    except Exception as exc:
        print(f"[Suggest] skipped ({exc})")

    posts = run_actor(token, "apify~instagram-post-scraper",
                      {"username": names, "resultsLimit": RESULTS_LIMIT,
                       "onlyPostsNewerThan": f"{DAYS_BACK} days"}, "Step 2 posts")
    print(f"  scraped {len(posts)} posts (last {DAYS_BACK} days, "
          f"<= {RESULTS_LIMIT}/account)")

    rows = to_rows(posts, followers, today)
    write_rows(rows, today)


def _fb_key(item, urls):
    key = comp_key(item.get("facebookUrl") or item.get("pageUrl") or item.get("inputUrl") or "")
    if key not in urls:
        key = (item.get("pageName") or "").lower() or key
    return key


def scrape_fb(token, urls, today):
    followers = {}

    def take(pages):
        for pg in pages:
            key = _fb_key(pg, urls)
            c = pg.get("followers") or pg.get("likes") or 0
            if key and c:
                followers[key] = int(c)

    take(run_actor(token, FB_PAGES_ACTOR,
                   {"startUrls": [{"url": u} for u in urls.values()]}, "Step 1 FB pages"))
    # The pages scraper now and then returns an empty item for a page that is
    # fine in a browser; one retry for just those pages usually fills it in.
    missing = {k: u for k, u in urls.items() if k not in followers}
    if missing:
        print(f"  no followers for {', '.join(missing)} - retrying once")
        try:
            take(run_actor(token, FB_PAGES_ACTOR,
                           {"startUrls": [{"url": u} for u in missing.values()]},
                           "Step 1b FB pages retry"))
        except Exception as exc:
            print(f"  retry failed ({exc})")
    still = [k for k in urls if k not in followers]
    print(f"  followers for {len(followers)}/{len(urls)}: "
          + ", ".join(f"{k} {v:,}" for k, v in followers.items())
          + (f" | still missing: {', '.join(still)}" if still else ""))

    posts = run_actor(token, FB_POSTS_ACTOR,
                      {"startUrls": [{"url": u} for u in urls.values()],
                       "resultsLimit": FB_RESULTS_LIMIT}, "Step 2 FB posts")
    got = {_fb_key(p, urls) for p in posts if p.get("postId")}
    empty = {k: u for k, u in urls.items() if k not in got and k in followers}
    if empty:
        print(f"  no posts from {', '.join(empty)} - retrying once")
        try:
            posts += run_actor(token, FB_POSTS_ACTOR,
                               {"startUrls": [{"url": u} for u in empty.values()],
                                "resultsLimit": FB_RESULTS_LIMIT}, "Step 2b FB posts retry")
        except Exception as exc:
            print(f"  retry failed ({exc})")
    print(f"  scraped {len(posts)} posts (<= {FB_RESULTS_LIMIT}/page)")
    return select(*fb_records(posts, followers, set(urls), today))


def scrape_xhs(token, urls, today):
    items = run_actor(token, XHS_ACTOR,
                      {"profileUrls": list(urls.values()), "includeNotes": True,
                       "maxNotesPerProfile": XHS_RESULTS_LIMIT}, "Step 1 小红书 profiles + notes")
    for it in items:
        prof = it.get("profile") or {}
        print(f"  {prof.get('nickname') or it.get('_user_id')}: {prof.get('fans') or 0:,} 粉, "
              f"{len(it.get('notes') or [])} notes")
    return select(*xhs_records(items, today))


def write_rows(rows, today):
    if rows:
        for i in range(0, len(rows), 100):
            sb("posts?on_conflict=post_id", method="POST", data=rows[i:i+100],
               prefer="resolution=merge-duplicates,return=minimal")
        print(f"[Upsert] {len(rows)} rows written")

        # An IG 403 usually means the CDN signature expired, not that the video
        # is gone. This sync just refreshed those URLs — clear the fail marks so
        # transcription gets another shot with the fresh links.
        mark = urllib.parse.quote("(转录失败)")
        sb(f"posts?transcript=eq.{mark}&last_synced=eq.{today}",
           method="PATCH", data={"transcript": None}, prefer="return=minimal")
        print("[Upsert] reopened previously-failed transcripts with fresh URLs")
    else:
        print("[Upsert] nothing passed the filter — check the per-account table "
              "above, then loosen the Variables or add more competitors")

    try:
        cleanup()
    except Exception as exc:
        print(f"[Cleanup] skipped ({exc})")

    print("Done.")


if __name__ == "__main__":
    main()
