"""酷我音乐（kuwo）与咪咕音乐（migu）公开曲库元数据检索模块。

与 tools/fetch_qq.py、tools/fetch_kugou.py 保持统一的曲目字典契约：
  {"id": str, "name": str, "artists": str, "album": str, "dur_ms": int, "pic": str}
仅用于公开元数据检索，不涉及登录态与绕过鉴权。
"""
import ast
import html
import json
import re
import requests

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"


def _norm_text(s):
    return re.sub(r"[\s·.\-_]+", "", str(s or "").strip().casefold())


def _artist_matches(song_artists, query_artist):
    """判断歌曲歌手字段是否包含目标歌手（支持 G.E.M.邓紫棋 / 邓紫棋 这类前缀变体）。"""
    q = _norm_text(query_artist)
    sa = _norm_text(song_artists)
    if not q or not sa:
        return False
    if q in sa or sa in q:
        return True
    # 去掉英文艺名前缀后再比（如 G.E.M.邓紫棋 -> 邓紫棋）
    q_cn = re.sub(r"^[a-z0-9.\s\-_]+", "", str(query_artist or "").strip().casefold())
    if len(q_cn) >= 2 and q_cn in sa:
        return True
    return False


def _kuwo_cover(raw_short, mv_pic):
    s = str(raw_short or "").strip()
    if s:
        if s.startswith("http"):
            return s
        s = re.sub(r"^120/", "500/", s)
        return "https://img4.kuwo.cn/star/albumcover/" + s.lstrip("/")
    m = str(mv_pic or "").strip()
    return m if m.startswith("http") else ""


def hot_songs_kw(artist, limit=30, timeout=8):
    """查询酷我音乐公开检索接口，返回匹配目标歌手的热门曲目列表。"""
    q = str(artist or "").strip()
    if not q:
        return []
    # 去掉 G.E.M. 等符号前缀提升酷我命中率
    q_search = re.sub(r"^[A-Za-z0-9.]+\s*", "", q).strip() or q
    r = requests.get(
        "http://search.kuwo.cn/r.s",
        params={
            "all": q_search,
            "ft": "music",
            "itemset": "web_2013",
            "client": "kt",
            "pn": 0,
            "rn": max(limit * 2, 40),
            "rformat": "json",
            "encoding": "utf8",
        },
        headers={"User-Agent": UA},
        timeout=timeout,
    )
    r.raise_for_status()
    text = r.text.strip()
    try:
        data = json.loads(text)
    except ValueError:
        # 酷我旧接口返回单引号类 JSON，使用安全的 ast.literal_eval 解析字面量
        data = ast.literal_eval(text)
    items = (data or {}).get("abslist") or []

    matched, fallback = [], []
    seen = set()
    for it in items:
        rid = str(it.get("MUSICRID") or "").replace("MUSIC_", "").strip()
        name = html.unescape(str(it.get("SONGNAME") or "")).replace("\xa0", " ").strip()
        if not name:
            continue
        artists = html.unescape(str(it.get("ARTIST") or "")).replace("\xa0", " ").replace("&", " / ").strip()
        album = html.unescape(str(it.get("ALBUM") or "")).replace("\xa0", " ").strip()
        try:
            dur_ms = int(float(it.get("DURATION") or 0)) * 1000
        except (TypeError, ValueError):
            dur_ms = 0
        pic = _kuwo_cover(it.get("web_albumpic_short"), it.get("hts_MVPIC"))
        key = (name.lower(), artists.lower())
        if key in seen:
            continue
        seen.add(key)
        row = {
            "id": rid or name,
            "name": name,
            "artists": artists or q,
            "album": album,
            "dur_ms": dur_ms,
            "pic": pic,
        }
        if _artist_matches(artists, q):
            matched.append(row)
        else:
            fallback.append(row)

    def _kw_rank(item):
        nl = item["name"].lower()
        sc = 0
        if item.get("pic"):
            sc += 20
        if item.get("album"):
            sc += 10
        for bad, pen in (("dj", 45), ("翻唱", 40), ("伴奏", 45), ("变速", 35), ("降调", 35), ("串烧", 40), ("live", 18), ("现场", 18), ("演唱会", 18), ("remix", 15)):
            if bad in nl and bad not in q.lower():
                sc -= pen
        return sc

    pool = matched or fallback
    pool.sort(key=_kw_rank, reverse=True)
    return pool[:limit]


def hot_songs_mg(artist, limit=30, timeout=8):
    """查询咪咕音乐公开检索接口，返回匹配目标歌手的热门曲目列表。"""
    q = str(artist or "").strip()
    if not q:
        return []
    q_search = re.sub(r"^[A-Za-z0-9.]+\s*", "", q).strip() or q
    r = requests.get(
        "https://pd.musicapp.migu.cn/MIGUM3.0/v1.0/content/search_all.do",
        params={
            "text": q_search,
            "pageNo": 1,
            "pageSize": max(limit * 2, 40),
            "searchSwitch": json.dumps({"song": 1}),
        },
        headers={
            "User-Agent": UA,
            "Referer": "https://music.migu.cn/",
            "channel": "0146951",
        },
        timeout=timeout,
    )
    r.raise_for_status()
    data = r.json()
    items = ((data or {}).get("songResultData") or {}).get("result") or []

    matched, fallback = [], []
    seen = set()
    for it in items:
        name = str(it.get("name") or "").strip()
        if not name:
            continue
        singers = [str(s.get("name") or "").strip() for s in (it.get("singers") or []) if isinstance(s, dict) and s.get("name")]
        artists = " / ".join(singers)
        albums = it.get("albums") or []
        album = str(albums[0].get("name") or "").strip() if albums and isinstance(albums[0], dict) else ""
        imgs = [x for x in (it.get("imgItems") or []) if isinstance(x, dict) and x.get("img")]
        pic = ""
        if imgs:
            hi = next((x["img"] for x in imgs if x.get("imgSizeType") == "03"), imgs[-1]["img"])
            pic = str(hi).strip()
            if pic.startswith("http://"):
                pic = "https://" + pic[7:]
        sid = str(it.get("copyrightId") or it.get("id") or name)
        key = (name.lower(), artists.lower())
        if key in seen:
            continue
        seen.add(key)
        row = {
            "id": sid,
            "name": name,
            "artists": artists or q,
            "album": album,
            "dur_ms": 0,
            "pic": pic,
        }
        if _artist_matches(artists, q):
            matched.append(row)
        else:
            fallback.append(row)

    def _kw_rank(item):
        nl = item["name"].lower()
        sc = 0
        if item.get("pic"):
            sc += 20
        if item.get("album"):
            sc += 10
        for bad, pen in (("dj", 45), ("翻唱", 40), ("伴奏", 45), ("变速", 35), ("降调", 35), ("串烧", 40), ("live", 18), ("现场", 18), ("演唱会", 18), ("remix", 15)):
            if bad in nl and bad not in q.lower():
                sc -= pen
        return sc

    pool = matched or fallback
    pool.sort(key=_kw_rank, reverse=True)
    return pool[:limit]
