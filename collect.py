"""
연예인 유튜브 채널 데이터 모으기 (GitHub Actions에서 하루 한 번 실행)

- 유튜브 공식 API 키는 저장소 Secret(YT_API_KEY)에서 읽습니다. 코드나 사이트에는 키가 없습니다.
- 결과는 out/ 폴더에 저장되고, 워크플로가 data 브랜치에 올립니다.
    out/list.json        목록 화면용 요약 (채널마다 구독자·최근 한 달 최고 조회수·마지막 업로드)
    out/ch/<채널ID>.json  채널 화면·분석용 (동영상·Shorts·라이브·재생목록·댓글·날짜별 기록)
    out/ids.json         핸들 → 채널 ID (다음 실행 때 다시 찾지 않도록)
    out/history.json     날짜별 구독자·채널 전체 조회수 (최근 120일)
- 이전 결과는 prev/ 폴더(data 브랜치)에서 읽습니다.
"""
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

KEY = os.environ.get("YT_API_KEY", "").strip()
API = os.environ.get("YT_API_BASE", "https://www.googleapis.com/youtube/v3/")
HERE = Path(__file__).resolve().parent
PREV = HERE / "prev"
OUT = HERE / "out"
KST = timezone(timedelta(hours=9))
NOW = datetime.now(timezone.utc)
TODAY = NOW.astimezone(KST).strftime("%Y-%m-%d")
DORMANT_DAYS = 183
UNITS = {"n": 0}
STOP = {"quota": False}


class ApiError(Exception):
    def __init__(self, reason, msg=""):
        super().__init__(f"{reason}: {msg}")
        self.reason = reason


def yt(path, cost=1, **params):
    if STOP["quota"]:
        raise ApiError("quotaExceeded", "이미 오늘 사용량을 다 씀")
    q = urllib.parse.urlencode(dict(params, key=KEY))
    last = None
    for k in range(3):
        try:
            with urllib.request.urlopen(API + path + "?" + q, timeout=30) as r:
                UNITS["n"] += cost
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            UNITS["n"] += cost
            try:
                err = json.loads(e.read().decode("utf-8")).get("error", {})
            except Exception:
                err = {}
            reason = ((err.get("errors") or [{}])[0].get("reason")) or str(e.code)
            if reason in ("quotaExceeded", "dailyLimitExceeded"):
                STOP["quota"] = True
            if e.code >= 500 and k < 2:
                time.sleep(2 * (k + 1))
                continue
            raise ApiError(reason, err.get("message", ""))
        except Exception as e:  # 네트워크 오류
            last = e
            time.sleep(2 * (k + 1))
    raise ApiError("network", str(last))


def load(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")


def iso_sec(s):
    m = re.match(r"P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", s or "")
    if not m:
        return 0
    d, h, mi, se = (int(x or 0) for x in m.groups())
    return d * 86400 + h * 3600 + mi * 60 + se


def days_ago(iso):
    try:
        return (NOW - datetime.fromisoformat(iso.replace("Z", "+00:00"))).total_seconds() / 86400
    except Exception:
        return 1e9


# ------------------------------------------------------------------ 채널 ID 찾기
def resolve_ids(channels, ids):
    need = [c for c in channels if c["h"] not in ids]
    print(f"채널 ID 찾기: {len(need)}개")

    def one(c):
        h = c["h"]
        try:
            if h.startswith("@"):
                d = yt("channels", part="id", forHandle=h)
                if d.get("items"):
                    return h, d["items"][0]["id"]
            else:
                d = yt("search", cost=100, part="snippet", type="channel", maxResults=1, q=h)
                if d.get("items"):
                    return h, d["items"][0]["snippet"]["channelId"]
        except ApiError as e:
            print("  ID 실패", h, e)
        return h, None

    with ThreadPoolExecutor(8) as ex:
        for h, cid in ex.map(one, need):
            if cid:
                ids[h] = cid


# ------------------------------------------------------------------ 영상
def video_details(vids, kind):
    out = []
    for i in range(0, len(vids), 50):
        d = yt("videos", part="snippet,statistics,contentDetails,liveStreamingDetails",
               id=",".join(vids[i:i + 50]), maxResults=50)
        for it in d.get("items", []):
            st, sn = it.get("statistics", {}), it.get("snippet", {})
            pub = (it.get("liveStreamingDetails") or {}).get("actualStartTime") or sn.get("publishedAt", "")
            out.append({"id": it["id"], "t": sn.get("title", ""),
                        "v": int(st["viewCount"]) if "viewCount" in st else None,
                        "like": int(st["likeCount"]) if "likeCount" in st else None,
                        "cmt": int(st["commentCount"]) if "commentCount" in st else None,
                        "sec": iso_sec((it.get("contentDetails") or {}).get("duration")),
                        "pub": pub, "kind": kind})
    order = {v: i for i, v in enumerate(vids)}
    return sorted(out, key=lambda x: order.get(x["id"], 0))


def playlist_ids(pid, n=50):
    try:
        d = yt("playlistItems", part="contentDetails", playlistId=pid, maxResults=n)
    except ApiError as e:
        if e.reason in ("playlistNotFound", "forbidden", "404", "notFound"):
            return []
        raise
    return [x["contentDetails"]["videoId"] for x in d.get("items", [])]


def comments_for(vids, owner):
    out = []
    for v in vids:
        try:
            d = yt("commentThreads", part="snippet", videoId=v["id"], order="relevance", maxResults=50, textFormat="plainText")
        except ApiError as e:
            if e.reason == "quotaExceeded":
                raise
            continue
        for t in d.get("items", []):
            s = t["snippet"]["topLevelComment"]["snippet"]
            if (s.get("authorChannelId") or {}).get("value") == owner:
                continue
            out.append({"vid": v["id"], "txt": (s.get("textOriginal") or "")[:600], "author": s.get("authorDisplayName", ""),
                        "like": s.get("likeCount", 0), "reply": t["snippet"].get("totalReplyCount", 0),
                        "pub": s.get("publishedAt", "")})
    top_like = sorted(out, key=lambda x: -x["like"])[:10]
    top_reply = sorted([x for x in out if x["reply"] > 0], key=lambda x: -x["reply"])[:10]
    return {"like": top_like, "reply": top_reply, "videos": [v["id"] for v in vids], "n": len(out)}


def collect_channel(cid, meta, prev_detail):
    """채널 하나의 자세한 정보. 실패하면 예전 파일을 그대로 씀."""
    pre = "UU" + cid[2:]
    last_any = ""
    try:
        d = yt("playlistItems", part="contentDetails", playlistId=pre, maxResults=1)
        items = d.get("items") or []
        if items:
            last_any = items[0]["contentDetails"].get("videoPublishedAt", "")
    except ApiError as e:
        if e.reason == "quotaExceeded":
            raise
    dormant = not last_any or days_ago(last_any) > DORMANT_DAYS
    detail = {"id": cid, "at": NOW.isoformat(), "lastAny": last_any, "dormant": dormant}
    if dormant:
        return detail
    longs = video_details(playlist_ids("UULF" + cid[2:]), "long")
    shorts = video_details(playlist_ids("UUSH" + cid[2:]), "short")
    lives = video_details(playlist_ids("UULV" + cid[2:]), "live")
    if not longs and not shorts and not lives:  # 분류 목록이 없는 채널은 전체 업로드로
        longs = video_details(playlist_ids(pre), "long")
    detail.update(long=longs, short=shorts, live=lives)
    try:
        d = yt("playlists", part="snippet,contentDetails", channelId=cid, maxResults=50)
        detail["pls"] = [{"id": p["id"], "t": p["snippet"]["title"], "n": p["contentDetails"].get("itemCount", 0),
                          "img": ((p["snippet"].get("thumbnails") or {}).get("medium") or {}).get("url", "")}
                         for p in d.get("items", []) if p.get("contentDetails", {}).get("itemCount")]
    except ApiError as e:
        if e.reason == "quotaExceeded":
            raise
        detail["pls"] = (prev_detail or {}).get("pls", [])
    allv = [v for v in longs + shorts + lives if v.get("v") is not None]
    recent = [v for v in allv if days_ago(v["pub"]) <= 30]
    pick = sorted(recent or longs[:10] or allv[:10], key=lambda x: -(x["v"] or 0))[:5]
    detail["cm"] = comments_for(pick, cid) if pick else {"like": [], "reply": [], "videos": [], "n": 0}
    return detail


# ------------------------------------------------------------------ 실행
def main():
    if not KEY:
        sys.exit("YT_API_KEY가 없습니다. 저장소 Settings → Secrets → Actions에 넣어 주세요.")
    channels = json.loads((HERE / "channels.json").read_text(encoding="utf-8"))
    ids = load(PREV / "ids.json", {})
    hist = load(PREV / "history.json", {})
    prev_list = {c["h"]: c for c in load(PREV / "list.json", {}).get("channels", [])}

    resolve_ids(channels, ids)
    uniq = sorted({ids[c["h"]] for c in channels if c["h"] in ids})

    meta = {}
    for i in range(0, len(uniq), 50):
        d = yt("channels", part="snippet,statistics,brandingSettings", id=",".join(uniq[i:i + 50]), maxResults=50)
        for it in d.get("items", []):
            sn, st, br = it.get("snippet", {}), it.get("statistics", {}), it.get("brandingSettings", {})
            th = sn.get("thumbnails") or {}
            banner = (br.get("image") or {}).get("bannerExternalUrl", "")
            meta[it["id"]] = {"title": sn.get("title", ""), "desc": (sn.get("description") or "")[:1500],
                              "custom": sn.get("customUrl", ""),
                              "avatar": (th.get("high") or th.get("medium") or th.get("default") or {}).get("url", ""),
                              "banner": banner + "=w2120-fcrop64=1,00005a57ffffa5a8-k-c0xffffffff-no-nd-rj" if banner else "",
                              "subs": None if st.get("hiddenSubscriberCount") else int(st.get("subscriberCount", 0)),
                              "vcount": int(st.get("videoCount", 0)), "views": int(st.get("viewCount", 0))}
    print(f"채널 정보: {len(meta)}개 · 지금까지 {UNITS['n']} 사용")

    # 새로 넣은 채널(ofc 표시) 중 소개글에 official이 들어간 채널은 사이트에서 뺀다
    excluded = []
    for c in channels:
        cid = ids.get(c["h"])
        if c.get("ofc") and cid in meta and "official" in (meta[cid]["desc"] or "").lower():
            excluded.append({"name": c["name"], "h": c["h"], "title": meta[cid]["title"]})
    ex_h = {e["h"] for e in excluded}
    channels = [c for c in channels if c["h"] not in ex_h]
    uniq = sorted({ids[c["h"]] for c in channels if c["h"] in ids})
    print(f"소개글 official 제외: {len(excluded)}개")

    # 날짜별 기록 (구독자·채널 전체 조회수)
    for cid, m in meta.items():
        days = hist.setdefault(cid, {})
        days[TODAY] = [m["subs"], m["views"]]
        for k in sorted(days)[:-120]:
            del days[k]

    details = {}

    def one(cid):
        prev = load(PREV / "ch" / f"{cid}.json", None)
        try:
            return cid, collect_channel(cid, meta.get(cid, {}), prev), None
        except ApiError as e:
            return cid, prev, str(e)

    fails = []
    with ThreadPoolExecutor(6) as ex:
        for n, (cid, det, err) in enumerate(ex.map(one, uniq), 1):
            if det:
                details[cid] = det
            if err:
                fails.append((cid, err))
            if n % 50 == 0:
                print(f"  {n}/{len(uniq)} · 사용 {UNITS['n']}")

    # 채널 파일 + 목록
    rows = []
    for c in channels:
        cid = ids.get(c["h"])
        m = meta.get(cid, {}) if cid else {}
        det = details.get(cid) or {}
        row = {"g": c["g"], "name": c["name"], "h": c["h"], "id": cid}
        if not cid or not m:
            old = prev_list.get(c["h"])
            rows.append(old or dict(row, missing=True))
            continue
        row.update({k: m[k] for k in ("title", "custom", "avatar", "subs", "vcount", "views")})
        row["lastAny"] = det.get("lastAny", "")
        row["dormant"] = bool(det.get("dormant", False))
        if not det:
            row["stale"] = True  # 오늘 자세한 정보를 못 모음
        longs = det.get("long") or []
        rec = [v for v in longs if days_ago(v["pub"]) <= 30 and v.get("v") is not None]
        best = max(rec, key=lambda x: x["v"]) if rec else None
        row["best"] = {"id": best["id"], "v": best["v"], "t": best["t"]} if best else None
        row["recentN"] = len(rec)
        rows.append(row)
        if det:
            full = dict(det, **{k: m[k] for k in ("title", "desc", "custom", "avatar", "banner", "subs", "vcount", "views")})
            full["hist"] = hist.get(cid, {})
            save(OUT / "ch" / f"{cid}.json", full)

    save(OUT / "list.json", {"updated": NOW.isoformat(), "units": UNITS["n"], "fails": len(fails), "channels": rows,
                             "excluded": excluded})
    save(OUT / "ids.json", ids)
    save(OUT / "history.json", hist)
    print(f"끝: 채널 {len(rows)}개 · 실패 {len(fails)}개 · API 사용 {UNITS['n']}")
    for cid, err in fails[:20]:
        print("  실패", cid, err)


if __name__ == "__main__":
    main()
