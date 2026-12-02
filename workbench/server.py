#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
网易云商品图工作台 —— 本地服务端

把已有的命令行脚本串成可视化工作台:
    fetch163.py / fetch_qq.py  抓取(CDN 母版封面, 非截图; 双源自动回退)
    make_player.py             合成(30x50mm 方形封面播放界面)
    make_keychain.py           合成(1920 钥匙扣商品图, 5 层)
    make_keychain_shop.py      合成(白底/透明底商品图, 可拼版)
    make_vinyl.py              合成(黑胶播放界面, 1:2 竖图)
    make_set.py                批处理(热门前 N 首 + 占位图剔除 + 总览)

只有 requests / Pillow / numpy 三个依赖, HTTP 服务用标准库, 不引入框架。

启动:
    python server.py                  # 默认 8765, 自动开浏览器
    python server.py --port 9000      # 指定端口
    python server.py --no-browser     # 不自动开浏览器
    python server.py --force          # 结束已在运行的旧实例并重启

单实例保证:
    启动前先探测端口上是不是本工作台（/api/ping）。
    是 → 只打开浏览器，不再起第二个进程。
    ⚠️ 为什么必须这样：Windows 下 SO_REUSEADDR 是「允许抢占」语义，
       两个进程能同时绑定 8765，请求被随机分发，而 JOBS 表在各自内存里，
       于是「提交任务」和「查进度」落到不同进程 → 行为随机错乱。
       详见 Server 类的注释。

接口一览:
    GET  /                       工作台页面
    GET  /api/ping               健康检查（pid / version / 各项能力：钥匙扣·商品图·黑胶·专辑）
    GET  /api/artist?name=&source=   查歌手 + 热门歌曲列表(只查不下载)
                                     加 &albums=1 时顺便带回全部专辑
                                     (albumList / albumCount)；专辑那一段失败只写
                                     albumError，不影响热门部分(部分成功)
    GET  /api/albums?name=&limit=    查歌手**全部专辑**列表(只查不下载；专辑全集模式用)
    GET  /api/song?name=&source=     查单曲候选（QQ 结果优先，带 QQ 角标）
    GET  /api/state?id=          任务进度 / 结果
    GET  /api/zip?id=            打包下载整组(ZIP)
    GET  /assets/<job>/<rel>     预览单张图
    POST /api/run                创建并启动任务
    POST /api/upload?name=       上传封面图(原始字节流)
    POST /api/reveal             在资源管理器打开输出目录
    GET  /api/jobs               作品库列表（商品图 + 迷你CD 两类合并，新的在前）
    POST /api/jobs/delete        把作品**移入回收站**（不是删除，可捞回）
                                 {id,cat} 单条 ／ {ids:[{id,cat},…]} 批量（逐条报账）

日志:
    workbench/server.log         请求留痕 + 异常堆栈（超过 2MB 自动转到 .1）
"""
import io
import json
import math
import os
import shutil
import socket
import sys
import tempfile
import threading
import time
import traceback
import urllib.request
import uuid
import zipfile
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, unquote, urlparse

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
TOOLS = os.path.join(ROOT, "tools")
sys.path.insert(0, TOOLS)

# 必须在任何 HTTP 请求之前：本机 HTTP_PROXY 会把 127.0.0.1 也送去代理，
# 于是自家接口返回 502 / 空 404（「刚才还好好的」就是它）。见 tools/noproxy.py
import noproxy  # noqa: E402,F401

# 依赖自检: 缺东西时给一句人话, 而不是甩一段 ImportError 堆栈
_missing = []
for _m in ("PIL", "numpy", "requests"):
    try:
        __import__(_m)
    except ImportError:
        _missing.append({"PIL": "pillow"}.get(_m, _m))
if _missing:
    print("缺少依赖: " + ", ".join(_missing))
    print("请执行:  pip install pillow numpy requests")
    sys.exit(1)

from PIL import Image, ImageDraw, ImageFont, ImageOps  # noqa: E402
# 「专辑包装工坊」(packaging_*) 是**另做的独立工作台**，按用户要求不接入本工作台：
# 文件仍保留在 workbench/ 内，需要时把下面这行 import 与 do_GET/do_POST 里的
# `PACKAGING.handle(...)` 两处分发恢复，即重新挂上。
# from packaging_service import SERVICE as PACKAGING  # noqa: E402
from design_service import SERVICE as DESIGN  # noqa: E402
# 作品库合并：迷你CD 的任务落在另一个目录（outputs/迷你CD设计/），
# 必须拿到它的 OUT_DIR / list_projects / trash_project 才能并进同一份列表。
import design_service as DSDESIGN  # noqa: E402
import music_player_service as PLAYER  # noqa: E402
import artist_catalog  # noqa: E402
from product_export import (  # noqa: E402
    MAX_PRODUCT_ARCHIVE_BYTES, MAX_PRODUCT_BYTES, encode_product_jpeg, save_product_archive,
)

from fetch163 import (  # noqa: E402
    API, artist_top_songs, album_songs, cover_url, download, get_json,
    resolve_picurl, safe_name, search,
)
from fetch_qq import (  # noqa: E402
    MAX_COVER as QQ_MAX_COVER, comment_total_q, cover_url_q,
    download as download_q, hot_songs_q, search_album_q,
    search_singer_mid, search_song as search_song_q,
)
from fetch_kugou import (  # noqa: E402
    album_cover_url as kugou_cover_url,
    search_album as search_album_kg,
    search_singer as search_singer_kg,
    search_song as search_song_kg,
    singer_hot_songs as hot_songs_kg,
)
from fetch_extra import hot_songs_kw, hot_songs_mg  # noqa: E402
from make_player import make as make_player  # noqa: E402
from player_style import renderable_style_count, resolve_player_style  # noqa: E402
from make_set import (  # noqa: E402
    LEAD_MIN, comment_total, contact_sheet, fmt_dur, hot_songs, hot_songs_ex,
    human, is_placeholder, lead_rate, norm, normalize_cover, save_retry, FONT_BD,
)

# 钥匙扣商品图（5 层合成）。缺贴片/曲线时只让这一项功能不可用，
# 不让整个工作台起不来 —— 封面和播放界面本来就能独立工作。
try:
    import make_keychain as KC
    _KC_IMPORT_ERR = None
except Exception as _e:                      # pragma: no cover
    KC, _KC_IMPORT_ERR = None, f"{type(_e).__name__}: {_e}"

# 白底商品图（product shot）：纯白/透明底、钥匙扣当主角，支持竖长/方形与拼版。
# 与上面 KC 同属可选能力，缺素材时只让这一项不可用。
try:
    import make_keychain_shop as SHOP
    _SHOP_IMPORT_ERR = None
except Exception as _e:                      # pragma: no cover
    SHOP, _SHOP_IMPORT_ERR = None, f"{type(_e).__name__}: {_e}"

# 黑胶播放界面（1:2 竖图）：只有字体依赖，没有贴片素材，所以几乎不会缺。
# 仍然按可选能力处理 —— 万一 pillow 版本不支持某个 API，也只让这一项不可用。
try:
    import make_vinyl as VINYL
    _VINYL_IMPORT_ERR = None
except Exception as _e:                      # pragma: no cover
    VINYL, _VINYL_IMPORT_ERR = None, f"{type(_e).__name__}: {_e}"

# 专辑图（封面母版 + 专辑卡 + 专辑墙）：纯字体依赖；网络部分在函数内延迟 import。
try:
    import make_album as ALBUM
    _ALBUM_IMPORT_ERR = None
except Exception as _e:                      # pragma: no cover
    ALBUM, _ALBUM_IMPORT_ERR = None, f"{type(_e).__name__}: {_e}"

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

OUT_ROOT = os.path.join(ROOT, "outputs", "工作台")
UPLOAD_DIR = os.path.join(OUT_ROOT, "_uploads")
os.makedirs(UPLOAD_DIR, exist_ok=True)

# ---------------- 身份与日志 ----------------
# APP_ID 用于「单实例检测」：启动时先问端口上是不是自己，
# 是就只开浏览器不再起第二个进程（详见 main()）。
APP_ID = "minuet-cover-workbench"
VERSION = "1.11.0"   # 1.11.0: 作品库（唯一入口 + 品类筛选 + 批量选择 + 一键回收）
                     #         歌手搜索合并（一个入口，两个出口，下游两条链路未改）
                     # 1.10.0: 迷你CD 设计工作台（单张 + 批量多专辑 + 对照图/打印）
LOG_FILE = os.path.join(HERE, "server.log")
_LOG_LOCK = threading.Lock()
_MISSING_JOBS = set()   # 已经提醒过的陌生 job id（只用于日志去重）


def slog(tag, msg):
    """服务端日志。写文件便于事后定位——之前只 print 到控制台，
    一旦重定向就被 Python 块缓冲吞掉，出问题时日志是空的，白排查。"""
    line = "[%s] %-7s %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), tag, msg)
    try:
        with _LOG_LOCK:
            if os.path.exists(LOG_FILE) and os.path.getsize(LOG_FILE) > 2_000_000:
                os.replace(LOG_FILE, LOG_FILE + ".1")
            with io.open(LOG_FILE, "a", encoding="utf-8") as f:
                f.write(line)
    except Exception:
        pass
    try:
        sys.stdout.write(line)
        sys.stdout.flush()
    except Exception:
        pass

# 30mm x 50mm @1000DPI -> 1181 x 1968 px
DEFAULTS = {
    "top": 10,
    "width": 1181,
    "dpi": 1000,
    "ratio": 1968 / 1181,
    "likes": "999w+",          # 红心数网易云不公开, 只能是文案
    "comments": "auto",        # auto = 取接口真实评论数
    "listeners": "999+人",     # 在线人数同样不公开
    "quality": "极高音质",
    "playlist": "我喜欢的音乐",
    "played": 0.0,
    "vip": True,
    "follow": True,
    "playbackMode": "loop",
    "playerSkinId": "",
    "allow_placeholder": False,
    "source": "auto",          # auto=网易云优先,版权缺失自动切 QQ
    "dedupe": True,            # 同名歌曲只留热度最高的一版
    "coverSize": 1492,         # 正方形封面母版边长（= 画布里"清晰封面"的边长，1:1 用上）
    "keychain": False,         # 是否同时出「钥匙扣商品图」（5 层合成）
    "keychainStyle": "classic", # 兼容旧任务的单款字段
    "keychainStyles": ["classic", "square_ring"], # 钥匙扣商品图外壳款式（可多选）
    "shop": False,             # 是否同时出「白底商品图」（product shot）
    "shopCanvas": ["long", "square"],   # 商品图画布：config/canvas_presets.json 里的 key，可多选
    "shopStyle": "classic",       # 兼容旧任务的单款字段
    "shopStyles": ["classic", "square_ring"], # 商品图钥匙扣外壳款式（可多选）
    "shopBg": "both",          # 商品图底色: white 白底 / transparent 透明 / both
    "shopGrid": True,          # 商品图是否另出拼版总览
    "vinyl": False,            # 是否同时出「黑胶播放界面」（1:2 竖图）
    "vinylWidth": 1200,        # 黑胶图宽（高 = 2×宽）；900/1200/1500 三档给前端选
    "playerPrint": True,       # 播放界面 A4 印刷拼版（4×8，旋转后裁切）
    "playerPrintLayout": "landscape32",
    "albumCard": True,         # 专辑模式：是否出「专辑卡」（每张专辑一张方形卡）
    "albumWall": True,         # 专辑模式：是否出「专辑墙总览」（全部封面拼版）
    "albumCardSize": 1500,     # 专辑卡边长；1200/1500/2000 三档给前端选
    "albumMax": 0,             # 专辑模式：最多取前 N 张（0 = 全部）
}

JOBS = {}
LOCK = threading.Lock()

MIME = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".zip": "application/zip",
    ".pdf": "application/pdf",
    ".ico": "image/x-icon",
    ".ttf": "font/ttf",
    ".otf": "font/otf",
}


# ---------------------------------------------------------------- 任务管理

def new_job(title, mode, opt=None):
    jid = uuid.uuid4().hex[:10]
    d = os.path.join(OUT_ROOT, jid)
    os.makedirs(os.path.join(d, "covers"), exist_ok=True)
    os.makedirs(os.path.join(d, "players"), exist_ok=True)
    t0 = time.time()
    job = {
        "id": jid, "title": title, "mode": mode,
        "status": "running", "log": [],
        "done": 0, "total": 0, "phase": "准备中",
        "items": [], "skipped": [], "error": None,
        "overview": None, "keychainOverview": None, "shopGrids": [], "zip": None,
        "playerPrints": [],
        "playerFoldPrints": [],
        "albumWall": None,
        "dir": d,
        "elapsed": 0.0, "t0": t0,
        # 作品库用：任务一建就落盘，哪怕进程中途被杀，磁盘上也有这条记录（状态 running）
        "created": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t0)),
        "opt": dict(opt or {}),
    }
    with LOCK:
        JOBS[jid] = job
    save_meta(job)          # 先落一条"进行中"，重启后至少能看到任务存在过
    return job


def log(job, msg, level="info"):
    line = {"t": time.strftime("%H:%M:%S"), "m": str(msg), "lv": level}
    with LOCK:
        job["log"].append(line)
        if len(job["log"]) > 600:
            del job["log"][:-400]


def snap(job):
    """返回可 JSON 序列化的任务快照（playerPath 是内部字段, 不下发）"""
    with LOCK:
        items = []
        for it in job["items"]:
            d = dict(it)
            d.pop("playerPath", None)      # 内部字段：本机绝对路径，不下发
            d.pop("coverPath", None)
            d.pop("keychainPath", None)
            d.pop("keychainPaths", None)
            d.pop("vinylPath", None)
            d.pop("shopPaths", None)
            d.pop("albumPath", None)
            d.pop("cardPath", None)
            items.append(d)
        return {
            "id": job["id"], "title": job["title"], "mode": job["mode"],
            "status": job["status"], "phase": job["phase"],
            "done": job["done"], "total": job["total"],
            "log": list(job["log"]),
            "items": items,
            "skipped": list(job["skipped"]),
            "error": job["error"],
            "overview": job["overview"],
            "keychainOverview": job.get("keychainOverview"),
            "vinylOverview": job.get("vinylOverview"),
            "playerPrints": list(job.get("playerPrints") or []),
            "playerFoldPrints": list(job.get("playerFoldPrints") or []),
            "albumWall": job.get("albumWall"),
            "shopGrids": job.get("shopGrids") or [],
            "elapsed": round(job["elapsed"], 1),
        }


def url_of(job, rel):
    """把任务内相对路径转成前端可直接用的 URL

    ⚠️ Windows 的 os.path.relpath 返回反斜杠（players\\01 xxx.png），
       直接 quote 会变成 players%5C01…，部分浏览器会加载不出图。
       统一转成正斜杠再编码。
    """
    if not rel:
        return None
    rel = rel.replace("\\", "/")
    return f"/assets/{job['id']}/{quote(rel)}"


# ---------------------------------------------------------------- 作品库元数据
#
# JOBS 是**进程内存**里的表，进程一重启就全没了（前端刷新后 /api/state 直接 404）。
# 但 outputs/工作台/<id>/ 里的图是实打实留在磁盘上的 —— 之前这些成果没有任何索引，
# 用户重开工作台就"找不到上次做的东西"了。
# meta.json 就是给这些目录补一份自描述索引：一个目录 = 一条作品记录，
# 不依赖进程内存，重启后依然能列出、回看、重下。

META_NAME = "meta.json"
META_SCHEMA = 1


def _rel(job, p):
    """路径 → 任务目录内的相对 posix 路径。

    元数据里只存相对路径：`outputs/工作台/<id>/` 整个目录可以搬走/改名/打包给
    别人，索引依然有效；存绝对路径的话换个盘符、换个用户就全废了。
    """
    if not p:
        return None
    p = str(p)
    if not os.path.isabs(p):
        return p.replace("\\", "/")
    try:
        return os.path.relpath(p, job["dir"]).replace("\\", "/")
    except Exception:
        return None


def _meta_of(job):
    """从内存任务对象抽出可持久化的元数据（**调用方需持有 LOCK**）。"""
    items = []
    for it in job.get("items", []):
        player = _rel(job, it.get("playerPath"))
        items.append({
            "rank": it.get("rank"), "name": it.get("name"),
            "artist": it.get("artist"), "album": it.get("album"),
            "dur": it.get("dur"), "comments": it.get("comments"),
            "mm": it.get("mm"),
            "cover": _rel(job, it.get("coverPath")),
            "player": player,
            # 播放界面同时存了 png 与 jpg（同名不同后缀），不必再占一个字段
            "playerJpg": (os.path.splitext(player)[0] + ".jpg") if player else None,
            "keychain": _rel(job, it.get("keychainPath")),
            "keychains": {style: _rel(job, path)
                          for style, path in (it.get("keychainPaths") or {}).items()},
            "vinyl": _rel(job, it.get("vinylPath")),
            "shop": dict(it.get("shopPaths") or {}),
            # 专辑模式：一张专辑一张封面母版 + 一张专辑卡
            "albumCover": _rel(job, it.get("albumPath")),
            "albumCard": _rel(job, it.get("cardPath")),
            "date": it.get("date"), "tracks": it.get("tracks"),
            "type": it.get("type"),
        })

    return {
        "schema": META_SCHEMA,
        "id": job["id"],
        "title": job["title"],
        "mode": job["mode"],
        "status": job["status"],
        "phase": job.get("phase"),
        "error": job.get("error"),
        "created": job.get("created"),
        "createdTs": job.get("t0"),
        "elapsed": round(job.get("elapsed") or 0.0, 1),
        "total": job.get("total"), "done": job.get("done"),
        "artist": job.get("artist"), "source": job.get("source"),
        "skipped": list(job.get("skipped") or []),
        "opt": job.get("opt") or {},
        "overview": job.get("overviewFile"),
        "keychainOverview": job.get("keychainOverviewFile"),
        "vinylOverview": job.get("vinylOverviewFile"),
        "playerPrints": list(job.get("playerPrints") or []),
        "playerFoldPrints": list(job.get("playerFoldPrints") or []),
        "albumWall": job.get("albumWallFile"),
        "shopGrids": list(job.get("shopGrids") or []),
        "counts": {
            "songs": len(items),
            "keychain": sum(1 for i in items if i.get("keychain")),
            "vinyl": sum(1 for i in items if i.get("vinyl")),
            "shop": sum(len(i.get("shop") or {}) for i in items),
            "grids": len(job.get("shopGrids") or []),
            "prints": len(job.get("playerPrints") or []) + len(job.get("playerFoldPrints") or []),
            "albums": sum(1 for i in items if i.get("albumCover")),
            "albumCards": sum(1 for i in items if i.get("albumCard")),
        },
        "items": items,
    }


def save_meta(job):
    """把任务元数据写成 <任务目录>/meta.json。

    ⚠️ 三层保险，绝不能让它拖累出图主流程（元数据是附属品，写失败不该让任务失败）：
      1) 整个函数吞异常，只记一条 warn；
      2) 先写 .tmp 再 os.replace —— 原子替换。否则用户强杀/断电会留下半个 JSON，
         下次 json.load 直接炸，一条脏数据能把整个作品库列表带崩；
      3) 取 job 数据与写盘各自持有 LOCK 的**短临界区**，不长时间占锁。
    """
    try:
        with LOCK:
            data = _meta_of(job)
        path = os.path.join(job["dir"], META_NAME)
        tmp = path + ".tmp"
        with io.open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)          # 原子替换：读到的要么是旧版，要么是新版
    except Exception as e:
        slog("WARN", "meta 写入失败 %s: %s: %s"
             % (job.get("id"), type(e).__name__, e))


def load_meta(jid):
    """读某个任务的 meta.json；不存在或损坏都返回 None（不抛）。"""
    path = os.path.join(OUT_ROOT, jid, META_NAME)
    try:
        with io.open(path, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else None
    except FileNotFoundError:
        return None
    except Exception as e:
        slog("WARN", "meta 读取失败 %s: %s: %s" % (jid, type(e).__name__, e))
        return None


def list_meta():
    """列出磁盘上所有历史任务，新的在前。

    以**磁盘目录**为准（而不是内存 JOBS），所以重启后列表依然完整。
    任何一条 meta 损坏都只跳过它自己，不影响其余记录。
    """
    out = []
    try:
        names = os.listdir(OUT_ROOT)
    except OSError:
        return out
    for jid in names:
        if jid.startswith("_"):        # _uploads 之类的内部目录
            continue
        d = load_meta(jid)
        if not d:
            continue
        if not d.get("id"):
            d["id"] = jid               # meta 里漏写 id 就用目录名兜底
        out.append(d)
    out.sort(key=_meta_ts, reverse=True)
    return out


def _safe_jid(jid):
    """jid 必须是 uuid4().hex[:10] 的形状（**ASCII** 字母数字，可带连字符）。

    `/assets/<jid>/<rel>` 与删除接口都拿它直接拼路径，必须挡掉 `..`、`/`、`\\`、
    盘符冒号这些能越出 outputs/工作台/ 的写法。
    ⚠️ 不能只用 `str.isalnum()`：它会把「工作台」「１２３」这类 Unicode 也放行。
    那些虽然不含分隔符、穿越不了，但没必要开口子 —— 白名单就写死 ASCII。
    """
    jid = (jid or "").strip()
    if not jid or len(jid) > 64:
        return None
    for ch in jid:
        if not (ch.isascii() and (ch.isalnum() or ch == "-")):
            return None
    return jid


def _asset_url(jid, rel):
    """作品库卡片用的资源 URL（rel 是任务目录内的相对路径）。"""
    if not rel:
        return None
    return "/assets/%s/%s" % (jid, quote(str(rel).replace("\\", "/")))


def _as_dict(v):
    """meta 是磁盘上的文件，可能被手改、也可能是旧版本写的 —— 一律不信任。"""
    return v if isinstance(v, dict) else {}


def _as_list(v):
    """同上：非 list 一律当空表。

    ⚠️ 不能写成 `v or []` —— 那只挡得住 None / 空表，`5`、`"abc"` 这种
    truthy 的非可迭代值照样漏过去，迭代时抛 TypeError，
    于是**整个 /api/jobs 500**（= 作品库直接打不开）。一条坏 meta 只该坏它自己。
    """
    return v if isinstance(v, list) else []


_FALSEY = {"", "0", "false", "no", "off", "none", "null"}


def _as_bool(v, default=False):
    """把请求里的布尔开关收敛成真 bool。

    前端发的是真布尔，但接口是裸的（curl / 手工 POST / 缓存的老页面都能打进来）。
    ⚠️ **不能直接 `bool(v)`**：`bool("false")` 是 True ——
    用户明确关掉的开关反而会被打开，且请求里写 `"false"` 看着毫无破绽。
    字符串按常见假值表判，其余非空串当真；数字 0 为假。
    """
    if v is None:
        return default
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return v != 0
    if isinstance(v, str):
        return v.strip().lower() not in _FALSEY
    return default


def _meta_ts(m):
    """排序键。createdTs 可能是数字、字符串、缺失或 None，
    直接拿它 sort 会在混合类型时抛 TypeError（Py3 不允许 int 与 str 比较）。"""
    t = m.get("createdTs")
    try:
        return float(t)
    except (TypeError, ValueError):
        return 0.0


def job_card(m):
    """把一条 meta.json 记录转成前端可直接渲染的卡片。

    历史任务的图**不靠内存**——只要磁盘目录还在，重启后照样能看、能下。
    `inMemory` 表示这个任务在当前进程里还活着（能看实时进度、能接着操作）。

    ⚠️ 这里对 meta 的每个字段都做了形状防御：一条被手改坏的 meta 只能让**它自己**
    这张卡片难看，绝不能让 `/api/jobs` 整个 500（那等于整个作品库打不开）。
    """
    jid = str(m.get("id") or "")
    raw = [x for x in _as_list(m.get("items")) if isinstance(x, dict)]

    thumb = None
    for it in raw:
        thumb = (_asset_url(jid, it.get("cover")) or _asset_url(jid, it.get("player"))
                 or _asset_url(jid, it.get("albumCover"))
                 or _asset_url(jid, it.get("albumCard")))
        if thumb:
            break

    items = []
    for it in raw:
        shop = _as_dict(it.get("shop"))
        items.append({
            "rank": it.get("rank"), "name": it.get("name"),
            "artist": it.get("artist"), "album": it.get("album"),
            "dur": it.get("dur"), "comments": it.get("comments"),
            "mm": it.get("mm"),
            "date": it.get("date"), "tracks": it.get("tracks"),
            "type": it.get("type"),
            "coverUrl": _asset_url(jid, it.get("cover")),
            "playerUrl": _asset_url(jid, it.get("player")),
            "playerJpgUrl": _asset_url(jid, it.get("playerJpg")),
            "keychainUrl": _asset_url(jid, it.get("keychain")),
            "keychainUrls": {str(style): _asset_url(jid, path)
                              for style, path in (it.get("keychains") or {}).items()},
            "vinylUrl": _asset_url(jid, it.get("vinyl")),
            "albumUrl": _asset_url(jid, it.get("albumCover")),
            "cardUrl": _asset_url(jid, it.get("albumCard")),
            "shopUrls": {str(k): _asset_url(jid, v) for k, v in shop.items()},
        })

    grids = [g for g in _as_list(m.get("shopGrids")) if isinstance(g, dict)]
    live = JOBS.get(jid)
    return {
        "id": jid,
        # 品类标记：迷你CD 那边是 "minicd"（见 design_job_card），这里是 "work"。
        # 作品库的筛选按钮靠它分拣；不给的话前端只能靠「不等于 minicd」反推，
        # 以后再加第三类就会误判 —— 显式写出来。
        "cat": CAT_WORK,
        "title": m.get("title"), "mode": m.get("mode"),
        # 内存里还活着就以内存状态为准（可能正 running），否则用落盘状态
        "status": (live.get("status") if live else m.get("status")),
        "phase": m.get("phase"), "error": m.get("error"),
        "created": m.get("created"), "createdTs": m.get("createdTs"),
        "elapsed": m.get("elapsed"),
        "total": m.get("total"), "done": m.get("done"),
        "artist": m.get("artist"), "source": m.get("source"),
        "counts": _as_dict(m.get("counts")),
        "inMemory": live is not None,
        "thumb": thumb,
        "overviewUrl": _asset_url(jid, m.get("overview")),
        "keychainOverviewUrl": _asset_url(jid, m.get("keychainOverview")),
        "vinylOverviewUrl": _asset_url(jid, m.get("vinylOverview")),
        "playerPrints": [{"label": x.get("label"),
                           "url": _asset_url(jid, x.get("file")),
                           "pdfUrl": _asset_url(jid, x.get("pdf"))}
                         for x in _as_list(m.get("playerPrints")) if isinstance(x, dict)],
        "playerFoldPrints": [{"label": x.get("label"), "kind": x.get("kind"),
                                "url": _asset_url(jid, x.get("file")),
                                "pdfUrl": _asset_url(jid, x.get("pdf"))}
                               for x in _as_list(m.get("playerFoldPrints")) if isinstance(x, dict)],
        "albumWallUrl": _asset_url(jid, m.get("albumWall")),
        "shopGrids": [{"label": g.get("label"),
                       "url": _asset_url(jid, g.get("file"))}
                      for g in grids],
        "items": items,
    }


# ---------------------------------------------------------------- 作品库统一
# 迷你CD设计的任务落在**另一个目录**（outputs/迷你CD设计/，见 design_service.OUT_DIR）
# —— 和商品图任务分开存放。以前它在作品库里根本看不到，「做过的迷你CD」得另找地方。
# 现在两类合并成**同一份列表、同一条时间线、同一套回看/下载/清理**。
#
# 🔴 资源地址不能混：商品图走 /assets/<jid>/<rel>（根 = outputs/工作台/，jobs_dir_of
#    会把越界路径挡掉），迷你CD 必须走 /api/design/file —— 两边各用各的，不互相借道。
WORK_TRASH = os.path.join(OUT_ROOT, "_trash")
CAT_MINI = "minicd"
CAT_WORK = "work"

_PART_LABEL = {"disc": "盘面", "cover": "封面折件", "strip": "封底条",
               "sheet": "版面总览", "print": "A4 打印拼版", "printPdf": "印刷 PDF"}


def _part_label(key):
    """件键 → 中文名。批量任务的键带序号（disc01 / print02），要还原出来。"""
    key = str(key or "")
    base = key.rstrip("0123456789") or key
    tag = key[len(base):]
    lab = _PART_LABEL.get(base, base)
    return (tag + " · " + lab) if tag else lab


def design_dir_of(jid):
    """迷你CD设计的任务目录（同样的形状校验 + realpath 越界校验）。"""
    jid = _safe_jid(jid)
    if not jid:
        return None
    root = os.path.realpath(str(DSDESIGN.OUT_DIR))
    d = os.path.realpath(os.path.join(root, jid))
    if d != root and not d.startswith(root + os.sep):
        return None
    return d if os.path.isdir(d) else None


def _card_ts(c):
    """合并排序用。createdTs 可能是数字、字符串或缺失，混合类型直接 sort 会抛。"""
    try:
        return float(c.get("createdTs"))
    except (TypeError, ValueError):
        return 0.0


def design_job_card(it):
    """design_service.list_projects() 的条目 → 作品库卡片。

    字段名**对齐 job_card**，前端 libRow / libDetail 不用大改就能渲染；
    再补迷你CD 专属的 parts / zipUrl / embedUrl。
    `it` 已经过 design_service 的逐字段形状防御，这里只负责拼展示字段。
    """
    jid = str(it.get("jid") or "")
    files = it.get("files") if isinstance(it.get("files"), dict) else {}
    album = str(it.get("album") or "")
    artist = str(it.get("artist") or "")

    parts = [{"key": k, "label": _part_label(k), "url": u}
             for k, u in files.items() if u]

    return {
        "id": jid,
        "cat": CAT_MINI,
        "title": album or ("批量任务 %s" % jid),
        "mode": CAT_MINI,
        "status": "done",
        "created": it.get("created"), "createdTs": it.get("ts"),
        "elapsed": None,
        "artist": artist, "source": None,
        "album": album,
        "batch": str(it.get("kind") or "").endswith("batch"),
        "mood": it.get("mood"), "style": it.get("style"),
        "hasAi": bool(it.get("hasAi")),
        "trackCount": it.get("trackCount"),
        "empty": bool(it.get("empty")),
        # 作品库单张卡片只认 counts.*，这里给个能读的总数
        "counts": {"minicd": it.get("count") or 1, "parts": it.get("fileCount") or 0},
        "inMemory": False,
        "thumb": it.get("thumb") or None,
        "coverUrl": files.get("cover") or files.get("cover01") or None,
        "discUrl": files.get("disc") or files.get("disc01") or None,
        "stripUrl": files.get("strip") or files.get("strip01") or None,
        "overviewUrl": files.get("sheet"),
        "zipUrl": it.get("zipUrl") or ("/api/design/zip?jid=%s" % jid),
        "embedUrl": "/design?jid=%s&embed=1&from=proj" % quote(jid),
        "parts": parts,
    }


def _work_trash(jid, d):
    """把商品图任务目录移入 outputs/工作台/_trash/（**移走，不是删除**）。"""
    stamp = time.strftime("%Y%m%d-%H%M%S")
    dest = os.path.join(WORK_TRASH, "%s-%s" % (stamp, jid))
    os.makedirs(dest, exist_ok=True)
    shutil.move(d, os.path.join(dest, jid))
    return os.path.join(dest, jid)


def _trash_one(jid, cat):
    """把**一条**作品移入回收站，返回 (payload, http_code)。

    单条接口与批量接口共用这一支。批量只负责「逐条调它并记账」，
    搬运本身与报错判定全在这里 —— 两条路各写一遍的话，迟早只改其中一处。

    返回码的语义（批量那条据此对账）：
      200 + ok=True  → 已经搬走，trashDir 是落点
      409            → 任务正在跑，不能搬
      404 / 500      → 没找到 / 搬运出错（error 是人话）
    """
    jid = (jid or "").strip()
    cat = (cat or "").strip()

    d = jobs_dir_of(jid)
    if d:
        with LOCK:
            live = JOBS.get(jid)
            if live and live.get("status") == "running":
                return {"error": "任务正在运行，等它跑完再回收"}, 409
        try:
            dest = _work_trash(jid, d)
        except Exception as e:
            return {"error": "%s: %s" % (type(e).__name__, e)}, 500
        with LOCK:
            JOBS.pop(jid, None)
        slog("SYS", "作品库回收商品图任务 %s → %s" % (jid, dest))
        return {"ok": True, "id": jid, "cat": CAT_WORK, "trashDir": dest,
                "note": "已移入回收站（未删除）"}, 200

    # 不是商品图任务 —— 交给迷你CD 那边（它自带形状与越界校验）
    if cat == CAT_MINI or design_dir_of(jid):
        try:
            r = DSDESIGN.trash_project(jid)
        except ValueError as e:
            return {"error": str(e)}, 404
        except Exception as e:
            # 原来这里只捕 ValueError：别的异常会往上冒，批量时会把整批打断
            return {"error": "%s: %s" % (type(e).__name__, e)}, 500
        if not isinstance(r, dict):
            r = {"ok": True}
        r = dict(r)
        r.setdefault("id", jid)   # 迷你CD 那边惯用 jid，批量要按 id 对账
        r["cat"] = CAT_MINI
        return r, 200

    return {"error": "job not found"}, 404


def jobs_dir_of(jid):
    """jid → 磁盘上的任务目录（已做形状校验与越界校验）。"""
    jid = _safe_jid(jid)
    if not jid:
        return None
    d = os.path.realpath(os.path.join(OUT_ROOT, jid))
    root = os.path.realpath(OUT_ROOT)
    if d != root and not d.startswith(root + os.sep):
        return None
    return d if os.path.isdir(d) else None


# ---------------------------------------------------------------- 钥匙扣商品图

# 贴片是 1.3MB PNG + 256 项色调曲线，解压一次约 0.2s。整组出图时逐张重读
# 会白等十几秒，所以缓存起来复用（进程级，只加载一次）。
_KC_CACHE = {"overlay": {}, "lut": None, "err": {}, "stamp": {}}


def _asset_stamp(style="classic"):
    """贴片+曲线的指纹（mtime + 大小），用来判断要不要重载"""
    st = []
    for p in (KC.style_info(style)["path"], KC.CURVE_JSON):
        try:
            s = os.stat(p)
            st.append(f"{int(s.st_mtime)}:{s.st_size}")
        except OSError:
            st.append("missing")
    return "|".join(st)


def keychain_assets(style="classic"):
    """惰性加载钥匙扣贴片与色调曲线。返回 (overlay, lut)，失败返回 (None, None)。

    贴片会被 tools/keychain_build.py 重新标定 —— 所以缓存记指纹，
    文件一变就自动重载，不必重启工作台（否则服务会一直拿旧贴片出图）。
    """
    if KC is None:
        return None, None
    style = KC.parse_style(style)
    stamp = _asset_stamp(style)
    if _KC_CACHE["overlay"].get(style) is None or _KC_CACHE["stamp"].get(style) != stamp:
        try:
            _KC_CACHE["overlay"][style], _KC_CACHE["lut"] = KC.prepare(style=style)
            _KC_CACHE["stamp"][style] = stamp
            _KC_CACHE["err"][style] = None
            slog("SYS", f"钥匙扣贴片「{style}」已载入（指纹 {stamp}）")
        except Exception as e:
            _KC_CACHE["err"][style] = f"{type(e).__name__}: {e}"
            slog("WARN", f"钥匙扣素材加载失败：{_KC_CACHE['err'][style]}")
    return _KC_CACHE["overlay"].get(style), _KC_CACHE["lut"]


def keychain_ready():
    """前端用来决定要不要显示这个开关；返回 (可用, 不可用原因)"""
    if KC is None:
        return False, f"钥匙扣模块不可用（{_KC_IMPORT_ERR}）"
    overlay, _ = keychain_assets()
    if overlay is None:
        return False, f"钥匙扣素材缺失：{_KC_CACHE['err'].get('classic')}"
    return True, None


def render_keychain(job, base, cpath, ppath, style="classic", product_base=None):
    """给一首歌追加一张钥匙扣商品图。返回 (相对路径, 失败原因)"""
    if KC is None:
        return None, f"钥匙扣模块不可用（{_KC_IMPORT_ERR}）"
    style = KC.parse_style(style)
    overlay, lut = keychain_assets(style)
    if overlay is None:
        return None, f"钥匙扣素材缺失（{_KC_CACHE['err'].get(style)}）"
    suffix = "" if style == "classic" else "-" + KC.style_info(style)["tag"]
    kpath = os.path.join(job["dir"], "keychain", base + "-钥匙扣" + suffix + ".jpg")
    try:
        KC.compose(cpath, ppath, kpath, overlay, lut, style=style, product_base=product_base)
    except Exception as e:
        return None, f"{type(e).__name__}: {e}"
    return os.path.relpath(kpath, job["dir"]), None


# ---------------------------------------------------------------- 白底商品图

# 贴片裁到钥匙扣外轮廓后只有 546×1456（原图 1920²），一次裁好复用，
# 和 _KC_CACHE 一样按指纹失效 —— 重标定贴片后不必重启服务。
_SHOP_CACHE = {"ov": {}, "err": {}, "stamp": None}

SHOP_BG_TAG = {"white": "", "transparent": "-透明"}


def shop_tag(kind):
    """画布 key → 文件名里的中文简称。

    预设现在是可配置的（tools/make_keychain_shop.py 读 config/canvas_presets.json），
    所以这里**不能写死映射表**，否则用户加完预设这里会 KeyError。
    """
    spec = getattr(SHOP, "CANVAS_SPEC", None) or {}
    return ((spec.get(kind) or {}).get("tag")) or kind


def shop_presets():
    """给前端的预设清单：[{key, label, tag}]，前端按它渲染画布按钮。

    tag 是短标签（按钮上用），label 是完整名字（tooltip 用）——
    预设可能很多，按钮上放完整名字会把侧栏撑爆。
    """
    spec = getattr(SHOP, "CANVAS_SPEC", None) or {}
    return [{"key": k, "label": v.get("label") or k, "tag": v.get("tag") or k}
            for k, v in spec.items()]


def shop_styles():
    """提供给前端的商品图实物款式；文件缺失的款式不下发。"""
    if SHOP is None:
        return []
    out = []
    for key, spec in getattr(SHOP, "STYLE_SPEC", {}).items():
        if os.path.isfile(spec.get("path", "")):
            out.append({"key": key, "label": spec.get("label") or key,
                        "tag": spec.get("tag") or key})
    return out


def shop_assets(style="classic"):
    """惰性载入指定实物款的裁切贴片；失败返回 None。"""
    if SHOP is None:
        return None
    style = SHOP.parse_style(style)
    spec = SHOP.style_info(style)
    try:
        s = os.stat(spec["path"])
        stamp = f"{int(s.st_mtime)}:{s.st_size}"
    except OSError:
        stamp = "missing"
    old_stamp = (_SHOP_CACHE["stamp"] or {}).get(style) if isinstance(_SHOP_CACHE["stamp"], dict) else None
    if _SHOP_CACHE["ov"].get(style) is None or old_stamp != stamp:
        try:
            _SHOP_CACHE["ov"][style] = SHOP.load_overlay_trimmed(style)
            if not isinstance(_SHOP_CACHE["stamp"], dict): _SHOP_CACHE["stamp"] = {}
            _SHOP_CACHE["stamp"][style] = stamp
            _SHOP_CACHE["err"][style] = None
            slog("SYS", f"商品图贴片「{style}」已裁切载入（指纹 {stamp}）")
        except Exception as e:
            _SHOP_CACHE["err"][style] = f"{type(e).__name__}: {e}"
            slog("WARN", f"商品图素材「{style}」加载失败：{_SHOP_CACHE['err'][style]}")
    return _SHOP_CACHE["ov"].get(style)


def shop_ready():
    """前端用来决定要不要显示这个开关；返回 (可用, 不可用原因)"""
    if SHOP is None:
        return False, f"商品图模块不可用（{_SHOP_IMPORT_ERR}）"
    if shop_assets() is None:
        return False, f"商品图素材缺失：{_SHOP_CACHE['err'].get('classic')}"
    return True, None


def shop_plan(opt):
    """把画布 / 底色选项收敛成实际的 (画布列表, 底色列表)。

    前端理论上只会传合法值，但接口是裸的（手工 POST 也能打进来），
    所以统一走 SHOP.parse_canvases 收敛。⚠️ **不能再用 long/square 写死白名单** ——
    预设是可配置的（config/canvas_presets.json），写死会把用户新增的画布当非法值丢掉。
    """
    canvases = SHOP.parse_canvases(opt.get("shopCanvas"))
    bg = opt.get("shopBg") if opt.get("shopBg") in ("white", "transparent", "both") else "both"
    bgs = ["white", "transparent"] if bg == "both" else [bg]
    return canvases, bgs


def _styles(value, parse, fallback="classic"):
    """将前端多选款式收敛为稳定、去重后的列表，并兼容历史单选任务。"""
    values = _as_list(value)
    if not values:
        values = [fallback]
    out = []
    for value in values:
        style = parse(value)
        if style not in out:
            out.append(style)
    return out


def keychain_styles(opt):
    value = opt.get("keychainStyles")
    if value is None:
        value = opt.get("keychainStyle", "classic")
    return _styles(value, KC.parse_style)


def shop_styles_selected(opt):
    value = opt.get("shopStyles")
    if value is None:
        value = opt.get("shopStyle", "classic")
    return _styles(value, SHOP.parse_style)


def shop_variant_key(style, kind, bg):
    # 历史的长条款键名保持不变，新款加前缀，旧任务和现有前端都能继续回看。
    return f"{kind}_{bg}" if style == "classic" else f"{style}__{kind}_{bg}"


def render_shop(job, base, ppath, opt):
    """给一首歌追加白底/透明底商品图。

    返回 ({变体键: 任务内相对路径}, 失败原因)；变体键形如 "long_white"。
    白底出 JPG、透明底出 PNG。
    """
    if SHOP is None:
        return {}, f"商品图模块不可用（{_SHOP_IMPORT_ERR}）"
    canvases, bgs = shop_plan(opt)
    out_dir = os.path.join(job["dir"], "shop")
    os.makedirs(out_dir, exist_ok=True)

    made, err = {}, None
    for style in shop_styles_selected(opt):
        ov = shop_assets(style)
        if ov is None:
            err = f"商品图素材缺失（{_SHOP_CACHE['err'].get(style)}）"
            log(job, f"  └ {SHOP.style_info(style)['label']}未出图：{err}", "warn")
            continue
        for kind in canvases:
            tag = shop_tag(kind)
            for bg in bgs:
                ext = ".png" if bg == "transparent" else ".jpg"
                style_tag = "" if style == "classic" else "-%s" % SHOP.style_info(style)["tag"]
                name = "%s-商品图-%s%s%s%s" % (base, tag, style_tag, SHOP_BG_TAG[bg], ext)
                p = os.path.join(out_dir, name)
                try:
                    im = SHOP.build_unit(ppath, ov, kind=kind, bg=bg, style=style)
                    SHOP.save_img(im, p, bg=bg)
                    im.close()
                except Exception as e:
                    err = f"{type(e).__name__}: {e}"
                    log(job, f"  └ 商品图 {tag}{SHOP_BG_TAG[bg]} 失败：{err}", "warn")
                    continue
                made[shop_variant_key(style, kind, bg)] = os.path.relpath(p, job["dir"])
    return made, (None if made else err)


# ---------------------------------------------------------------- 黑胶播放界面

# 黑胶图宽可选档位。上游 make_vinyl.make(width=) 决定了画布尺寸（高 = 2×宽），
# 这里收敛成白名单：接口是裸的（手工 POST 也能打进来），
# 用户传个 99999 会让服务端去分配 99999×199998 的图，直接把内存打死。
VINYL_WIDTHS = (900, 1200, 1500)
VINYL_DEFAULT_WIDTH = 1200


def vinyl_ready():
    """前端用来决定要不要显示这个开关；返回 (可用, 不可用原因)"""
    if VINYL is None:
        return False, f"黑胶模块不可用（{_VINYL_IMPORT_ERR}）"
    return True, None


def vinyl_width(opt):
    """把前端传来的宽度收敛到白名单档位（脏值 / 越界 / 非有限 → 回落默认）。

    ⚠️ 不能只 catch (TypeError, ValueError)：JSON 标准虽禁 Infinity，但
    **Python 的 json.loads 默认接受 `Infinity` / `NaN` 字面量**，
    而 `int(float('inf'))` 抛的是 **OverflowError** —— 漏掉它，这一首的黑胶会
    整个失败（日志里只有一句 OverflowError，看起来像"随机不出图"）。
    """
    try:
        w = int(opt.get("vinylWidth"))
    except (TypeError, ValueError, OverflowError):
        return VINYL_DEFAULT_WIDTH
    return w if w in VINYL_WIDTHS else VINYL_DEFAULT_WIDTH


def render_vinyl(job, base, cpath, title, artist, dur_s, opt, comments=""):
    """给一首歌追加一张黑胶播放界面图。返回 (相对路径, 失败原因)"""
    if VINYL is None:
        return None, f"黑胶模块不可用（{_VINYL_IMPORT_ERR}）"
    out_dir = os.path.join(job["dir"], "vinyl")
    os.makedirs(out_dir, exist_ok=True)
    vpath = os.path.join(out_dir, base + "-黑胶.jpg")
    played = opt.get("played")
    try:
        VINYL.make(cpath, vpath, title, artist, dur_s,
                   width=vinyl_width(opt),
                   played_ratio=(0.10 if played is None else played),
                   player_style=resolve_player_style(opt.get("playerSkinId")),
                   playback_mode=opt.get("playbackMode", "loop"),
                   likes=opt.get("likes", "999w+"), comments=comments,
                   quality=opt.get("quality", "极高音质"))
    except Exception as e:
        return None, f"{type(e).__name__}: {e}"
    return os.path.relpath(vpath, job["dir"]), None


# ---------------- 专辑图（专辑全集） ----------------

def album_brief(a):
    """专辑项 → 对外 JSON（/api/albums 与 /api/artist?albums=1 共用一套）。

    两处各写一遍序列化，字段只改一边就会长歪：同一个歌手，从「歌手」tab 看到的
    专辑和从 /api/albums 看到的会不一样（少个曲目数 / 少个日期），这种 bug 极难查。
    全部用 .get() 兜底 —— 单张专辑字段缺了不该让整个列表 500。
    """
    return {
        "id": a.get("id"),
        "name": a.get("name") or "", "date": a.get("date") or "",
        "tracks": a.get("tracks"), "type": a.get("type") or "",
        "company": a.get("company") or "", "pic": a.get("pic") or "",
    }


def album_ready():
    """专辑图能力探测：模块在不在 + 字体能不能加载。"""
    if ALBUM is None:
        return False, f"专辑模块不可用（{_ALBUM_IMPORT_ERR}）"
    return True, None


def album_card_size(opt):
    """专辑卡边长收敛到白名单档位（同 vinyl_width，OverflowError 必须一起 catch）。"""
    try:
        n = int(opt.get("albumCardSize"))
    except (TypeError, ValueError, OverflowError):
        return int(getattr(ALBUM, "CARD_DEFAULT_SIZE", 1500))
    sizes = tuple(getattr(ALBUM, "CARD_SIZES", (1200, 1500, 2000)))
    default = int(getattr(ALBUM, "CARD_DEFAULT_SIZE", 1500))
    return n if n in sizes else default


def album_limit(opt):
    """最多取前 N 张；0 / 非法 → 全部（0 表示不设上限）。"""
    try:
        n = int(float(opt.get("albumMax") or 0))
    except (TypeError, ValueError, OverflowError):
        return 0
    if not math.isfinite(float(n)):
        return 0
    return max(0, min(n, 400))


# ---------------------------------------------------------------- 单首渲染

def uploaded_cover_path(uid):
    """Return the stored upload selected as a cover override, without accepting paths."""
    uid = (uid or "").strip()
    if not uid:
        return None
    for name in os.listdir(UPLOAD_DIR):
        if name.startswith(uid + "."):
            path = os.path.join(UPLOAD_DIR, name)
            if os.path.isfile(path):
                return path
    return None


_comment_fetchers = ThreadPoolExecutor(max_workers=4, thread_name_prefix="song-comments")


def render_song(job, s, rank, opt):
    """下载封面 + 合成播放界面。返回 (item, 失败原因)"""
    cdir = os.path.join(job["dir"], "covers")
    pdir = os.path.join(job["dir"], "players")

    src = opt.get("_src", "163")

    # --- 评论数 ---
    comment_request = None
    if opt["comments"] == "auto" and src != "kugou":
        fetch_comments = comment_total_q if src == "qq" else comment_total
        comment_request = _comment_fetchers.submit(fetch_comments, s["id"])

    # --- 1) 正方形封面母版（统一裁成 coverSize 正方形）---
    tmp = os.path.join(cdir, safe_name(f"_probe {s['name']} - {s['artists']}.jpg"))
    custom_cover = uploaded_cover_path(opt.get("coverUpload"))
    c_url = ""
    if custom_cover:
        shutil.copyfile(custom_cover, tmp)
        got = True
        log(job, "使用当前歌曲的自定义封面覆盖")
    elif src == "qq":
        c_url = cover_url_q(s["pic"], QQ_MAX_COVER)      # QQ 源最大 800x800
        got = download_q(c_url, tmp)
    elif src == "kugou":
        # 酷狗给的是专辑封面直链（已把 {size} 占位符换成真实尺寸），
        # 直接下载即可，不能再拼 ?param=（那是网易云 CDN 的参数）。
        c_url = s.get("pic") or ""
        got = download_q(c_url, tmp) if c_url else 0
    else:
        # 🔴 请求 2000：网易云 CDN 只能降采样、不能超分，实测母版普遍 1400~2000
        #    （幻听/素颜 = 2000、晴天 1500、Always Online = 1400）。
        #    以前只请求 1000、再放大到画布里的 1492 ⇒ 白丢一半像素，封面发糊。
        c_url = cover_url(s["pic"], 2000)
        got = download(c_url, tmp)
    if not got:
        if comment_request:
            comment_request.cancel()
        log(job, f"下载失败 pic={s['pic'][:100]!r} url={c_url[:150]!r}", "err")
        return None, "封面下载失败"
    if not opt["allow_placeholder"] and is_placeholder(tmp):
        if comment_request:
            comment_request.cancel()
        try:
            os.remove(tmp)
        except OSError:
            pass
        return None, "无封面(CDN占位色带)"

    base = safe_name(f"{rank:02d} {s['name']} - {s['artists']}")
    cpath = os.path.join(cdir, base + ".jpg")
    os.replace(tmp, cpath)
    normalize_cover(cpath, int(opt.get("coverSize") or 1492))
    if opt["comments"] == "auto":
        count = comment_request.result() if comment_request else 0
        cmt = human(count) if count else "0+"
    else:
        cmt = str(opt["comments"])

    # --- 2) 30x50mm 播放界面 ---
    ppath = os.path.join(pdir, base + ".png")
    make_player(
        cpath, ppath, s["name"], s["artists"], int(s["dur_ms"] / 1000),
        width=opt["width"], played_ratio=opt["played"], playlist=opt["playlist"],
        likes=opt["likes"], comments=cmt, listeners=opt["listeners"],
        quality=opt["quality"], statusbar=False, ratio=opt["ratio"],
        vip=opt["vip"], follow=opt["follow"], video_tag=False, fav_loop=True, playback_mode=opt.get("playbackMode", "loop"),
        player_style=resolve_player_style(opt.get("playerSkinId")),
    )
    with Image.open(ppath) as _f:
        im = _f.convert("RGB")
    save_retry(im, ppath, dpi=(opt["dpi"], opt["dpi"]))
    jpath = os.path.join(pdir, base + ".jpg")
    save_retry(im, jpath, quality=96, dpi=(opt["dpi"], opt["dpi"]), subsampling=0)

    mm = (im.size[0] / opt["dpi"] * 25.4, im.size[1] / opt["dpi"] * 25.4)
    log(job, f"{s['name']} — {s['artists']}  {fmt_dur(s['dur_ms'])}  "
             f"评论 {cmt}  →  {im.size[0]}×{im.size[1]}px = "
             f"{mm[0]:.1f}×{mm[1]:.1f}mm", "ok")

    # --- 3) 钥匙扣商品图（可选，复用上面刚出的封面 + 播放界面）---
    kc_rel = {}
    if opt.get("keychain"):
        styles = keychain_styles(opt)
        product_base = None
        if KC is not None and len(styles) > 1:
            try:
                product_base = KC.prepare_product_base(cpath)
            except Exception as exc:
                log(job, f"钥匙扣共用背景生成失败：{type(exc).__name__}: {exc}", "warn")
        for style in styles:
            rel, kc_err = render_keychain(job, base, cpath, ppath, style, product_base)
            if rel:
                kc_rel[style] = rel
            else:
                log(job, f"  └ {KC.style_info(style)['label']}钥匙扣出图失败：{kc_err}", "warn")
        if kc_rel:
            labels = " / ".join(KC.style_info(style)["label"] for style in kc_rel)
            log(job, f"  └ 钥匙扣商品图 {len(kc_rel)} 款已出图：{labels}", "ok")

    # --- 4) 白底商品图（可选，复用刚出的播放界面当卡面）---
    shop_rel = {}
    if opt.get("shop"):
        shop_rel, shop_err = render_shop(job, base, ppath, opt)
        if shop_rel:
            log(job, f"  └ 商品图 {len(shop_rel)} 张已出图：{_shop_label(shop_rel)}", "ok")
        else:
            log(job, f"  └ 商品图出图失败：{shop_err}", "warn")

    # --- 5) 黑胶播放界面（可选，复用刚出的封面 + 歌曲信息）---
    vin_rel = None
    if opt.get("vinyl"):
        vin_rel, vin_err = render_vinyl(
            job, base, cpath, s["name"], s["artists"], int(s["dur_ms"] / 1000), opt, cmt)
        if vin_rel:
            log(job, f"  └ 黑胶播放界面 {vinyl_width(opt)}×{vinyl_width(opt) * 2} 已出图", "ok")
        else:
            log(job, f"  └ 黑胶出图失败：{vin_err}", "warn")

    return {
        "rank": rank, "name": s["name"], "artist": s["artists"],
        "album": s.get("album", ""), "dur": fmt_dur(s["dur_ms"]),
        "comments": cmt,
        "coverUrl": url_of(job, os.path.relpath(cpath, job["dir"])),
        "playerUrl": url_of(job, os.path.relpath(ppath, job["dir"])),
        "playerJpgUrl": url_of(job, os.path.relpath(jpath, job["dir"])),
        # keychainUrl / keychainPath 保留首张，保证旧作品库与旧前端仍能读取；
        # 新的多款数据放入 keychainUrls / keychainPaths。
        "keychainUrl": url_of(job, next(iter(kc_rel.values()), None)) if kc_rel else None,
        "keychainUrls": {style: url_of(job, rel) for style, rel in kc_rel.items()},
        "vinylUrl": url_of(job, vin_rel) if vin_rel else None,
        "shopUrls": {k: url_of(job, v) for k, v in shop_rel.items()},
        "mm": f"{mm[0]:.1f}×{mm[1]:.1f}mm",
        "coverPath": cpath,
        "playerPath": ppath,
        "keychainPath": (os.path.join(job["dir"], next(iter(kc_rel.values()))) if kc_rel else None),
        "keychainPaths": {style: os.path.join(job["dir"], rel) for style, rel in kc_rel.items()},
        "vinylPath": (os.path.join(job["dir"], vin_rel) if vin_rel else None),
        "shopPaths": shop_rel,
    }, None


def _shop_label(shop_rel):
    """把变体键列表说成人话：竖长·白底 / 淘宝·透明 …

    顺序跟着预设声明顺序走（用户能在 config/canvas_presets.json 里调整），
    不再写死 long/square —— 预设是可配置的。
    """
    tags = []
    for k in shop_rel:
        style, kind_bg = (k.split("__", 1) if "__" in k else ("classic", k))
        kind = kind_bg.rpartition("_")[0]
        style_name = SHOP.style_info(style).get("label", style)
        tags.append("%s·%s·%s" % (style_name, shop_tag(kind),
                                   "白底" if k.endswith("white") else "透明"))
    return " / ".join(tags)


PRINT_DPI = 600

# 播放界面是实际要裁切的卡片，模板不是单纯缩略图的视觉差异，而是不同的
# 纸张利用率 / 裁切习惯。默认值严格对齐用户现有的 4×8 横向密排。
PLAYER_PRINT_LAYOUTS = {
    "landscape32": {"label": "横向高密 · 32张", "cols": 4, "rows": 8,
                    "trim_mm": (50, 30), "rotate": True, "gap_mm": 0, "top_mm": 5},
    "portrait30": {"label": "竖向直排 · 30张", "cols": 6, "rows": 5,
                   "trim_mm": (30, 50), "rotate": False, "gap_mm": 0, "top_mm": None},
    "landscape21": {"label": "横向留缝 · 21张", "cols": 3, "rows": 7,
                    "trim_mm": (50, 30), "rotate": True, "gap_mm": 5, "top_mm": None},
}


def player_print_layout(value):
    """裸 API 传来的模板键只接受明确定义的三种。"""
    return value if value in PLAYER_PRINT_LAYOUTS else "landscape32"


def _mm_px(value, dpi=PRINT_DPI):
    return round(float(value) * dpi / 25.4)


def render_player_print_sheets(job, made, layout="landscape32", dpi=PRINT_DPI):
    """将每首 30×50mm 播放界面排为 A4 成品拼版。

    用户实际裁切流程是一张歌图重复印多份，而不是把不同歌曲缩在同一页：
    每种模板仍严格保留 30×50mm 成品尺寸；区别只是旋转方向、间距和每页数量。
    """
    if not made:
        return []
    out_dir = os.path.join(job["dir"], "print")
    os.makedirs(out_dir, exist_ok=True)

    spec = PLAYER_PRINT_LAYOUTS[player_print_layout(layout)]
    page_w, page_h = _mm_px(210, dpi), _mm_px(297, dpi)  # A4 portrait
    trim_w, trim_h = (_mm_px(n, dpi) for n in spec["trim_mm"])
    cols, rows, gap = spec["cols"], spec["rows"], _mm_px(spec["gap_mm"], dpi)
    paired = layout == "landscape32"
    # One-pixel vertical cut channel between cards.  Adjacent rows form
    # a two-card strip; a one-pixel channel separates each strip.
    col_at = lambda col: col * trim_w + (col if paired else col * gap)
    row_at = lambda row: row * trim_h + (row // 2 if paired else row * gap)
    grid_w = col_at(cols - 1) + trim_w
    grid_h = row_at(rows - 1) + trim_h
    origin_x = (page_w - grid_w) // 2
    origin_y = (_mm_px(spec["top_mm"], dpi) if spec["top_mm"] is not None
                else (page_h - grid_h) // 2)
    cut = (115, 115, 115)
    note_font = ImageFont.truetype(FONT_BD, _mm_px(2.3, dpi), index=0)
    out = []

    for item in made:
        ppath = item.get("playerPath")
        if not ppath or not os.path.isfile(ppath):
            continue
        page = Image.new("RGB", (page_w, page_h), "white")
        with Image.open(ppath) as source:
            card = source.convert("RGB")
            if spec["rotate"]:
                # 用户的横向模板：封面在左、播放控制区在右。
                card = card.transpose(Image.Transpose.ROTATE_90)
            card = ImageOps.fit(card, (trim_w, trim_h), method=Image.Resampling.LANCZOS)
        for row in range(rows):
            for col in range(cols):
                x = origin_x + col_at(col)
                y = origin_y + row_at(row)
                page.paste(card, (x, y))

        # The 1px channels themselves show the cut. Do not draw rectangles
        # over card artwork or insert a line between cards in the same pair.
        draw = ImageDraw.Draw(page)
        if paired:
            # Outer trim guides sit in the white margin, one pixel beyond
            # the artwork; horizontal guides span the sheet for easy alignment.
            outer = (95, 95, 95)
            top, bottom = origin_y - 1, origin_y + grid_h
            left, right = origin_x - 1, origin_x + grid_w
            draw.line((0, top, page_w - 1, top), fill=outer, width=1)
            draw.line((0, bottom, page_w - 1, bottom), fill=outer, width=1)
            # Long side guides continue through the top and lower white margin.
            draw.line((left, 0, left, page_h - 1), fill=outer, width=1)
            draw.line((right, 0, right, page_h - 1), fill=outer, width=1)
        else:
            for row in range(rows):
                for col in range(cols):
                    x = origin_x + col_at(col)
                    y = origin_y + row_at(row)
                    draw.rectangle((x, y, x + trim_w - 1, y + trim_h - 1), outline=cut, width=1)
        foot = (f"A4 · 30×50mm 播放界面 · {cols}×{rows} = {cols * rows} 张 · "
                "请以 100% 原尺寸打印")
        draw.text((origin_x, origin_y + grid_h + _mm_px(8, dpi)), foot,
                  font=note_font, fill=(105, 105, 105))

        base = safe_name(f"{item.get('rank', 0):02d} {item.get('name') or '播放界面'}")
        suffix = safe_name(f"播放界面-A4-{cols}x{rows}-{cols * rows}张")
        png = os.path.join(out_dir, base + "-" + suffix + ".jpg")
        pdf = os.path.join(out_dir, base + "-" + suffix + ".pdf")
        page.save(png, quality=98, subsampling=0, dpi=(dpi, dpi))
        page.save(pdf, "PDF", resolution=dpi, quality=98, subsampling=0)
        rel_png, rel_pdf = _rel(job, png), _rel(job, pdf)
        out.append({
            "label": (f"{item.get('rank', 0):02d} {item.get('name') or '播放界面'} · "
                      f"A4 印刷拼版（{spec['label']}）"),
            "file": rel_png, "url": url_of(job, rel_png),
            "pdf": rel_pdf, "pdfUrl": url_of(job, rel_pdf),
        })
        card.close()
        page.close()
    return out



def _dashed_line(draw, xy, length, dash, fill, width=1, vertical=False):
    """在对折卡中画可识别的虚线折线，保持居中且不改变卡片成品尺寸。"""
    x, y = xy
    for at in range(0, length, dash * 2):
        if vertical:
            draw.line((x, y + at, x, min(y + at + dash, y + length)), fill=fill, width=width)
        else:
            draw.line((x + at, y, min(x + at + dash, x + length), y), fill=fill, width=width)


def _fold_card_image(player_path, dpi=PRINT_DPI):
    """生成一张展开的对折卡：左、右页各 30×50mm，折好后为 30×50mm。"""
    half_w, card_h = _mm_px(30, dpi), _mm_px(50, dpi)
    card = Image.new("RGB", (half_w * 2, card_h), "white")
    with Image.open(player_path) as source:
        face = ImageOps.fit(source.convert("RGB"), (half_w, card_h), method=Image.Resampling.LANCZOS)
    card.paste(face, (0, 0))
    card.paste(face, (half_w, 0))
    draw = ImageDraw.Draw(card)
    cut = (42, 42, 42)
    fold = (92, 92, 92)
    draw.rectangle((0, 0, card.width - 1, card.height - 1), outline=cut, width=max(1, _mm_px(.18, dpi)))
    _dashed_line(draw, (half_w, 0), card_h, max(4, _mm_px(1.2, dpi)), fold, width=max(1, _mm_px(.18, dpi)), vertical=True)
    face.close()
    return card


def _crop_marks(draw, x, y, w, h, dpi=PRINT_DPI):
    """外置裁切角标；线在成品外，不压到播放器画面。"""
    off, ln = _mm_px(1.6, dpi), _mm_px(2.3, dpi)
    color, width = (55, 55, 55), max(1, _mm_px(.16, dpi))
    for px, py, sx, sy in ((x, y, -1, -1), (x + w, y, 1, -1), (x, y + h, -1, 1), (x + w, y + h, 1, 1)):
        draw.line((px + sx * off, py, px + sx * (off + ln), py), fill=color, width=width)
        draw.line((px, py + sy * off, px, py + sy * (off + ln)), fill=color, width=width)


def render_player_fold_prints(job, made, dpi=PRINT_DPI):
    """输出两种对折卡印刷文件：1:1 技术总览与可裁切 A4 拼版。

    每张物料展开为 60×50mm，中心虚线为折线，裁切后对折即得到 30×50mm 成品。
    """
    if not made:
        return []
    out_dir = os.path.join(job["dir"], "print")
    os.makedirs(out_dir, exist_ok=True)
    page_w, page_h = _mm_px(210, dpi), _mm_px(297, dpi)
    card_w, card_h = _mm_px(60, dpi), _mm_px(50, dpi)
    font_title = ImageFont.truetype(FONT_BD, _mm_px(4.2, dpi), index=0)
    font_label = ImageFont.truetype(FONT_BD, _mm_px(2.0, dpi), index=0)
    font_note = ImageFont.truetype(FONT_BD, _mm_px(1.55, dpi), index=0)
    line = (50, 50, 50)
    out = []

    for item in made:
        ppath = item.get("playerPath")
        if not ppath or not os.path.isfile(ppath):
            continue
        card = _fold_card_image(ppath, dpi)
        base = safe_name(f"{item.get('rank', 0):02d} {item.get('name') or '播放界面'}")

        # ① 1:1 技术总览：一张展开卡 + 裁切线、折线、尺寸标注、50mm 校验尺。
        proof = Image.new("RGB", (page_w, page_h), "white")
        draw = ImageDraw.Draw(proof)
        margin = _mm_px(14, dpi)
        draw.text((margin, _mm_px(13, dpi)), "30×50mm 对折播放卡 · 1:1 印刷版面总览", font=font_title, fill=line)
        draw.line((margin, _mm_px(22, dpi), page_w - margin, _mm_px(22, dpi)), fill=line, width=2)
        x, y = (page_w - card_w) // 2, _mm_px(62, dpi)
        proof.paste(card, (x, y))
        _crop_marks(draw, x, y, card_w, card_h, dpi)
        # 顶部展开尺寸 60mm；左右分别 30mm。
        dim_y = y - _mm_px(7, dpi)
        draw.line((x, dim_y, x + card_w, dim_y), fill=line, width=1)
        for px in (x, x + card_w // 2, x + card_w):
            draw.line((px, dim_y - _mm_px(1.5, dpi), px, dim_y + _mm_px(1.5, dpi)), fill=line, width=1)
        draw.text((x + _mm_px(9, dpi), dim_y - _mm_px(6, dpi)), "左页 30mm", font=font_label, fill=line)
        draw.text((x + card_w // 2 + _mm_px(7, dpi), dim_y - _mm_px(6, dpi)), "右页 30mm", font=font_label, fill=line)
        draw.text((x + card_w // 2 - _mm_px(7, dpi), dim_y + _mm_px(2, dpi)), "展开 60mm", font=font_label, fill=line)
        # 右侧成品高度标注。
        dim_x = x + card_w + _mm_px(9, dpi)
        draw.line((dim_x, y, dim_x, y + card_h), fill=line, width=1)
        draw.line((dim_x - _mm_px(1.5, dpi), y, dim_x + _mm_px(1.5, dpi), y), fill=line, width=1)
        draw.line((dim_x - _mm_px(1.5, dpi), y + card_h, dim_x + _mm_px(1.5, dpi), y + card_h), fill=line, width=1)
        draw.text((dim_x + _mm_px(2, dpi), y + card_h // 2 - _mm_px(3, dpi)), "高 50mm", font=font_label, fill=line)
        draw.text((x + card_w // 2 + _mm_px(3, dpi), y + _mm_px(4, dpi)), "折线", font=font_label, fill=(235, 235, 235))
        draw.text((x, y + card_h + _mm_px(8, dpi)), "外框实线＝裁切线　中间虚线＝对折线　折好后成品＝30×50mm", font=font_note, fill=(78, 78, 78))
        # 50mm 校验尺，打印后以物理尺复核，不依赖查看器缩放。
        ruler_y, ruler_x, ruler_len = page_h - _mm_px(31, dpi), margin, _mm_px(50, dpi)
        draw.text((ruler_x, ruler_y - _mm_px(7, dpi)), "50mm 校验尺（打印后实测）", font=font_label, fill=line)
        draw.line((ruler_x, ruler_y, ruler_x + ruler_len, ruler_y), fill=line, width=2)
        for n in range(0, 51, 5):
            px = ruler_x + _mm_px(n, dpi)
            tick = _mm_px(4 if n % 10 == 0 else 2.5, dpi)
            draw.line((px, ruler_y - tick, px, ruler_y + tick), fill=line, width=2 if n % 10 == 0 else 1)
        draw.text((ruler_x, page_h - _mm_px(18, dpi)), "打印请选择 100% 原尺寸；不要“适应页面”或缩放。", font=font_label, fill=line)
        proof_png = os.path.join(out_dir, base + "-对折卡-1比1印刷总览.jpg")
        proof_pdf = os.path.join(out_dir, base + "-对折卡-1比1印刷总览.pdf")
        proof.save(proof_png, quality=98, subsampling=0, dpi=(dpi, dpi)); proof.save(proof_pdf, "PDF", resolution=dpi, quality=98, subsampling=0)
        rel_png, rel_pdf = _rel(job, proof_png), _rel(job, proof_pdf)
        out.append({"kind": "proof", "label": f"{item.get('name') or '播放界面'} · 对折卡 1:1 印刷版面总览", "file": rel_png, "url": url_of(job, rel_png), "pdf": rel_pdf, "pdfUrl": url_of(job, rel_pdf)})
        proof.close()

        # ② 实际 A4 拼版：3×5 个展开卡，每张 60×50mm，保留裁切与折线。
        cols, rows = 3, 5
        sheet = Image.new("RGB", (page_w, page_h), "white")
        draw = ImageDraw.Draw(sheet)
        grid_w, grid_h = cols * card_w, rows * card_h
        ox, oy = (page_w - grid_w) // 2, _mm_px(19, dpi)
        draw.text((ox, _mm_px(8, dpi)), f"{item.get('name') or '播放界面'} · 30×50mm 对折卡 A4 拼版", font=font_label, fill=line)
        for row in range(rows):
            for col in range(cols):
                sx, sy = ox + col * card_w, oy + row * card_h
                sheet.paste(card, (sx, sy))
                _crop_marks(draw, sx, sy, card_w, card_h, dpi)
        foot_y = oy + grid_h + _mm_px(8, dpi)
        draw.text((ox, foot_y), "3×5＝15 张对折卡｜实线裁切、虚线对折｜折好后每张 30×50mm｜100% 原尺寸打印", font=font_note, fill=(82, 82, 82))
        sheet_png = os.path.join(out_dir, base + "-对折卡-A4-3x5-15张.jpg")
        sheet_pdf = os.path.join(out_dir, base + "-对折卡-A4-3x5-15张.pdf")
        sheet.save(sheet_png, quality=98, subsampling=0, dpi=(dpi, dpi)); sheet.save(sheet_pdf, "PDF", resolution=dpi, quality=98, subsampling=0)
        rel_png, rel_pdf = _rel(job, sheet_png), _rel(job, sheet_pdf)
        out.append({"kind": "sheet", "label": f"{item.get('name') or '播放界面'} · 对折卡 A4 裁切拼版（3×5＝15 张）", "file": rel_png, "url": url_of(job, rel_png), "pdf": rel_pdf, "pdfUrl": url_of(job, rel_pdf)})
        sheet.close(); card.close()
    return out


def finish(job, made, ar_name, total_label, src=None):
    """收尾: 生成总览 + ZIP"""
    tag = {"qq": " · QQ音乐", "163": " · 网易云"}.get(src, "")
    # ⚠️ 别默认每个 item 都有 playerPath：专辑模式的 item 只有封面/专辑卡，
    #    没做这层过滤会 KeyError，整个任务在最后一步炸掉（图都出了却报失败）。
    play_made = [it for it in made if it.get("playerPath")]
    if play_made:
        job["phase"] = "生成总览"
        grid = contact_sheet(
            [(it["playerPath"], f"{it['rank']:02d} {it['name']}") for it in play_made],
            os.path.join(job["dir"], "总览.jpg"),
            cols=min(5, len(play_made)),      # 不足 5 张时别留空列
            # 单曲调用方的 total_label 已经是“30×50mm”，批量调用方则是
            # “热门前 N 首”。只在后者补充尺寸，避免单曲标题重复两遍尺寸。
            title=(f"{ar_name} · {total_label}{tag}" if "30×50mm" in total_label
                   else f"{ar_name} · {total_label} · 30×50mm{tag}"),
        )
        job["overview"] = url_of(job, os.path.relpath(grid, job["dir"]))
        job["overviewFile"] = _rel(job, grid)
        log(job, "总览九宫格已生成", "ok")

    # 每首播放界面都另出一页 A4 生产拼版；它和电商预览总览用途不同，
    # 是用户可以直接打印、裁切的实际物料。
    if play_made and job.get("playerPrint", True):
        job["phase"] = "生成播放界面印刷拼版"
        job["playerPrints"] = render_player_print_sheets(
            job, play_made, job.get("playerPrintLayout", "landscape32"))
        if job["playerPrints"]:
            label = PLAYER_PRINT_LAYOUTS[player_print_layout(job.get("playerPrintLayout"))]["label"]
            log(job, f"播放界面 A4 印刷拼版已生成（{len(job['playerPrints'])} 页，{label}）", "ok")
        job["phase"] = "生成对折卡印刷版面"
        job["playerFoldPrints"] = render_player_fold_prints(job, play_made)
        if job["playerFoldPrints"]:
            log(job, f"对折播放卡印刷文件已生成（{len(job['playerFoldPrints'])} 份：1:1 总览 + A4 拼版）", "ok")

    # 钥匙扣总览（1:1，用方形缩略图，别按 3:5 压扁）
    kc_made = [(it, style, path)
               for it in made
               for style, path in (it.get("keychainPaths") or {}).items()]
    # 历史任务只有单张 keychainPath，仍可生成总览。
    if not kc_made:
        kc_made = [(it, "classic", it["keychainPath"])
                   for it in made if it.get("keychainPath")]
    if kc_made:
        job["phase"] = "生成钥匙扣总览"
        kgrid = contact_sheet(
            [(path, f"{it['rank']:02d} {it['name']} · {KC.style_info(style)['label']}")
             for it, style, path in kc_made],
            os.path.join(job["dir"], "总览-钥匙扣.jpg"),
            cols=min(5, len(kc_made)), thumb_w=300, ratio=1.0,
            title=f"{ar_name} · 钥匙扣商品图{tag}",
        )
        job["keychainOverview"] = url_of(job, os.path.relpath(kgrid, job["dir"]))
        job["keychainOverviewFile"] = _rel(job, kgrid)
        log(job, f"钥匙扣总览已生成（{len(kc_made)} 张）", "ok")

    # 黑胶总览（1:2 竖图 → ratio=2.0，并按比例收窄缩略宽，别让总览图过高）
    vn_made = [it for it in made if it.get("vinylPath")]
    if vn_made:
        job["phase"] = "生成黑胶总览"
        vgrid = contact_sheet(
            [(it["vinylPath"], f"{it['rank']:02d} {it['name']}") for it in vn_made],
            os.path.join(job["dir"], "总览-黑胶.jpg"),
            cols=min(5, len(vn_made)), thumb_w=170, ratio=2.0,
            title=f"{ar_name} · 黑胶播放界面{tag}",
        )
        job["vinylOverview"] = url_of(job, os.path.relpath(vgrid, job["dir"]))
        job["vinylOverviewFile"] = _rel(job, vgrid)
        log(job, f"黑胶总览已生成（{len(vn_made)} 张）", "ok")

    # 商品图拼版总览：用户选了哪几种画布就出几张（不再写死竖长/方形）
    shop_made = [it for it in made if it.get("shopPaths")]
    if shop_made and job.get("shopGrid", True) and SHOP is not None:
        job["phase"] = "生成商品图总览"
        grids = []
        # 要拼哪些「款式 + 画布」从实际产出反推。老款仍是 long_white，
        # 新款是 square_ring__long_white，二者要分开拼，不能混进同一张总览。
        seen = []
        for it in shop_made:
            for key in it["shopPaths"]:
                style, kind_bg = (key.split("__", 1) if "__" in key else ("classic", key))
                pair = (style, kind_bg.rpartition("_")[0])
                if pair not in seen:
                    seen.append(pair)
        order = list(getattr(SHOP, "CANVAS_SPEC", None) or {})
        seen.sort(key=lambda pair: (list(getattr(SHOP, "STYLE_SPEC", {})).index(pair[0])
                                    if pair[0] in getattr(SHOP, "STYLE_SPEC", {}) else 999,
                                    order.index(pair[1]) if pair[1] in order else 999))
        for style, kind in seen:
            style_name = SHOP.style_info(style).get("label", style)
            label = "%s · %s" % (style_name, shop_tag(kind))
            # 白底优先；用户只选了透明底就退而用透明底拼
            prefer = "white" if any(it["shopPaths"].get(shop_variant_key(style, kind, "white")) for it in shop_made) \
                else "transparent"
            units = []
            for it in shop_made:
                rel = it["shopPaths"].get(shop_variant_key(style, kind, prefer))
                if rel:
                    units.append(os.path.join(job["dir"], rel))
            if not units:
                continue
            try:
                ims = []
                for p in units:
                    with Image.open(p) as f:
                        # 🔴 必须转 RGBA：白底版落盘是 JPG（RGB），而 build_grid
                        #    内部用 alpha_composite，模式不匹配会抛
                        #    ValueError: images do not match。
                        #    CLI 那边单元是内存里现成的 RGBA，所以露不出这个问题。
                        ims.append(f.convert("RGBA"))
                g = SHOP.build_grid(ims, bg=prefer)
                bg_tag = "白底" if prefer == "white" else "透明"
                gname = "总览-商品图-%s-%s.%s" % (label.replace(" · ", "-"), bg_tag,
                                                "jpg" if prefer == "white" else "png")
                gpath = os.path.join(job["dir"], gname)
                SHOP.save_img(g, gpath, bg=prefer)
                grids.append({"label": f"商品图总览 · {label} · {bg_tag}",
                              "file": gname,
                              "url": url_of(job, gname)})
                log(job, f"商品图总览（{label}）已生成（{len(units)} 张，"
                         f"{g.width}×{g.height}）", "ok")
            except Exception as e:
                log(job, f"商品图总览（{label}）失败：{type(e).__name__}: {e}", "warn")
        job["shopGrids"] = grids

    with LOCK:
        job["elapsed"] = time.time() - job["t0"]
        job["status"] = "done"
        job["phase"] = "完成"
        job["artist"] = ar_name          # 作品库列表要显示"做的谁"，落盘留存
        job["source"] = src
    save_meta(job)                       # 收尾落盘：完成态的完整元数据


def fail(job, msg):
    with LOCK:
        job["status"] = "error"
        job["error"] = msg
        job["phase"] = "失败"
        job["elapsed"] = time.time() - job["t0"]
    log(job, msg, "err")
    save_meta(job)                       # 失败也要落盘：作品库要能看出"这条失败了"


# ---------------------------------------------------------------- 三种模式

def pick_source(artist, mode, want):
    """选源。返回 (src_used, ar, pool, notes)

    auto 模式：先查网易云，用**主唱命中率**判断该歌手版权是否在网易云；
    低于 LEAD_MIN 就自动切 QQ音乐。

    为什么要这层判断：网易云不会告诉你「没版权」，它会照样返回一堆
    「他给别人写的歌 + Live 合唱」（周杰伦前 35 首命中率仅 26%），
    直接出图就是错的。
    """
    src_used, ar, pool, notes = None, None, [], []
    fallback_ar, fallback_pool = None, []
    if mode not in ("auto", "all", "163", "qq", "kugou", "kuwo", "migu"):
        mode = "auto"

    if mode == "all":
        import re as _re
        # 五平台智能聚合：并行查询 QQ音乐 + 网易云 + 咪咕 + 酷狗 + 酷我，按歌名去重合并并保留每首歌真实来源
        def _fetch_163():
            a1, p1, e1 = hot_songs_ex(artist, want)
            if e1 or not p1:
                return None, [], e1
            for s in p1:
                s["_src"] = "163"
            return a1, p1, None

        def _fetch_qq():
            try:
                qmid, qname = search_singer_mid(artist)
                if not qmid:
                    return None, [], None
                pq = hot_songs_q(qmid, want)
                for s in pq:
                    s["_src"] = "qq"
                return {"id": qmid, "name": qname}, pq, None
            except Exception as exc:
                return None, [], f"{type(exc).__name__}: {exc}"

        def _fetch_kg():
            try:
                rows = search_singer_kg(artist, 10)
                exact = next((r for r in rows if r["name"] == artist), None)
                row = exact or (rows[0] if rows else None)
                if not row:
                    return None, [], None
                pk = hot_songs_kg(row["id"], min(want, 20))
                for s in pk:
                    s["_src"] = "kugou"
                return {"id": row["id"], "name": row["name"]}, pk, None
            except Exception as exc:
                return None, [], f"{type(exc).__name__}: {exc}"

        def _fetch_mg():
            try:
                pm = hot_songs_mg(artist, min(want, 25))
                for s in pm:
                    s["_src"] = "migu"
                return ({"id": artist, "name": artist} if pm else None), pm, None
            except Exception as exc:
                return None, [], f"{type(exc).__name__}: {exc}"

        def _fetch_kw():
            try:
                pw = hot_songs_kw(artist, min(want, 25))
                for s in pw:
                    s["_src"] = "kuwo"
                return ({"id": artist, "name": artist} if pw else None), pw, None
            except Exception as exc:
                return None, [], f"{type(exc).__name__}: {exc}"

        with ThreadPoolExecutor(max_workers=5) as ex:
            f_qq = ex.submit(_fetch_qq)
            f_163 = ex.submit(_fetch_163)
            f_mg = ex.submit(_fetch_mg)
            f_kg = ex.submit(_fetch_kg)
            f_kw = ex.submit(_fetch_kw)
            a_qq, p_qq, e_qq = f_qq.result()
            a_163, p_163, e_163 = f_163.result()
            a_mg, p_mg, e_mg = f_mg.result()
            a_kg, p_kg, e_kg = f_kg.result()
            a_kw, p_kw, e_kw = f_kw.result()

        ar = a_163 or a_qq or a_mg or a_kg or a_kw
        seen_names = set()
        merged = []
        # 优先保留网易云（若命中率达标）与 QQ音乐，再补咪咕、酷狗、酷我独有曲目
        order_pools = []
        if p_163 and lead_rate(p_163, artist) >= LEAD_MIN:
            order_pools.append(("网易云", p_163))
            order_pools.append(("QQ音乐", p_qq))
        else:
            order_pools.append(("QQ音乐", p_qq))
            if p_163:
                order_pools.append(("网易云", p_163))
        order_pools.append(("咪咕", p_mg))
        order_pools.append(("酷狗", p_kg))
        order_pools.append(("酷我", p_kw))

        src_counts = []
        for label, plist in order_pools:
            added = 0
            for s in plist:
                norm_n = _re.sub(r"[\s\(\（\[【].*?[\)\）\]】]|\s+", "", str(s.get("name") or "").lower())
                if not norm_n or norm_n in seen_names:
                    continue
                seen_names.add(norm_n)
                if s.get("_src") == "kugou" and not s.get("pic") and s.get("album_id"):
                    try:
                        s["pic"] = kugou_cover_url(s.get("album_id"))
                    except Exception:
                        s["pic"] = ""
                merged.append(s)
                added += 1
                if len(merged) >= max(want, 60):
                    break
            if added:
                src_counts.append(f"{label} {added} 首")
            if len(merged) >= max(want, 60):
                break
        if src_counts:
            notes.append("五平台聚合去重：" + " + ".join(src_counts))
        for label, err in (("QQ音乐", e_qq), ("网易云", e_163), ("咪咕", e_mg), ("酷狗", e_kg), ("酷我", e_kw)):
            if err:
                notes.append(f"⚠ {label}异常：{err}")
        return ("all" if merged else None), ar, merged, notes

    if mode == "migu":
        try:
            pool = hot_songs_mg(artist, want)
            if pool:
                ar = {"id": artist, "name": artist, "picUrl": pool[0].get("pic") or ""}
                src_used = "migu"
            else:
                notes.append("咪咕音乐没有找到该歌手的歌曲")
        except Exception as e:
            notes.append(f"⚠ 咪咕音乐接口异常：{type(e).__name__}: {e}")
        return src_used, ar, pool, notes

    if mode == "kuwo":
        try:
            pool = hot_songs_kw(artist, want)
            if pool:
                ar = {"id": artist, "name": artist, "picUrl": pool[0].get("pic") or ""}
                src_used = "kuwo"
            else:
                notes.append("酷我音乐没有找到该歌手的歌曲")
        except Exception as e:
            notes.append(f"⚠ 酷我音乐接口异常：{type(e).__name__}: {e}")
        return src_used, ar, pool, notes

    if mode in ("auto", "163"):
        ar, pool, err = hot_songs_ex(artist, want)
        if err:
            # ⚠️ 关键区分：这是**接口失败**，不是「该歌手没有版权」。
            # 老逻辑把两者混为一谈 → 网易云一被限流就静默切 QQ，
            # 还谎报「网易云没有该歌手」，同一个查询来回换源。
            notes.append(f"⚠ 网易云接口异常：{err}")
            ar, pool = None, []
            if mode == "163":
                notes.append("已锁定网易云源，请稍后重试（或把数据源改成“自动/QQ音乐”）")
                return None, None, [], notes
            notes.append("本次自动降级到 QQ音乐，内容仍可用，仅数据源变化")
        elif pool:
            rate = lead_rate(pool, artist)
            notes.append(f"网易云主唱命中率 {rate:.0%}（前 {len(pool)} 首）")
            if mode == "163" or rate >= LEAD_MIN:
                src_used = "163"
            else:
                notes.append(f"⚠ 低于 {LEAD_MIN:.0%} —— 该歌手版权不在网易云"
                             f"（榜单混入他人作品 / Live 合唱），尝试 QQ音乐补全")
                # QQ 临时不可用时，仍可返回网易云的可用结果，不能让搜索变成 500。
                fallback_ar, fallback_pool = ar, pool
                ar, pool = None, []
        else:
            notes.append("网易云没有这位歌手")
            ar = None

    if not pool and mode in ("auto", "qq"):
        try:
            qmid, qname = search_singer_mid(artist)
            if qmid:
                ar = {"id": qmid, "name": qname}
                pool = hot_songs_q(qmid, want)
                if pool:
                    src_used = "qq"
            if not pool:
                notes.append("QQ音乐也没找到可用歌曲")
        except Exception as e:
            notes.append(f"⚠ QQ音乐接口异常：{type(e).__name__}: {e}")
            if mode == "auto" and fallback_pool:
                # 网易云缺版权时会把“参与创作／Live 合唱”的条目混进歌手榜。
                # QQ 失效也不能把这些错歌展示成热门歌曲；最多保留主唱确实是
                # 当前歌手的少量可核对条目。
                primary = [s for s in fallback_pool
                           if (s.get("artists") or "").split("/", 1)[0].strip() == artist]
                if primary:
                    ar, pool, src_used = fallback_ar, primary, "163"
                    notes.append("QQ音乐暂不可用；已仅保留网易云中主唱完全匹配的歌曲")
                else:
                    notes.append("QQ音乐暂不可用；已拒绝展示网易云混入的合唱／创作歌曲")

    # 酷狗兜底：QQ 和网易云都拿不到池子时（接口限流/歌手只在这边有），再试酷狗。
    # 注意它必须在 QQ 的「保留网易云主唱匹配」之后 —— 那条路有经过核对的歌曲，
    # 优先级更高；酷狗是没得选时的第三选择。
    if not pool and mode in ("auto", "kugou"):
        try:
            rows = search_singer_kg(artist, 10)
            exact = next((r for r in rows if r["name"] == artist), None)
            row = exact or (rows[0] if rows else None)
            if row:
                kg_pool = hot_songs_kg(row["id"], want)
                if kg_pool:
                    # 封面懒解析：只解析即将进入制作的条目，避免一次打几十个专辑接口。
                    for s in kg_pool[:want + 5]:
                        s["pic"] = kugou_cover_url(s.get("album_id"))
                    ar = {"id": row["id"], "name": row["name"]}
                    pool = kg_pool
                    src_used = "kugou"
                    if not exact:
                        notes.append(f"酷狗侧按近似名匹配到歌手「{row['name']}」")
            if not pool:
                notes.append("酷狗音乐也没找到可用歌曲")
        except Exception as e:
            notes.append(f"⚠ 酷狗接口异常：{type(e).__name__}: {e}")

    return src_used, ar, pool or [], notes


def multi_search_songs(name, mode="auto", qq_request=None):
    """单曲多平台聚合搜索：QQ → 酷狗 → 网易云，同名去重，来源打标。

    顺序即优先级：QQ 的版权曲目最全、封面是母版；酷狗补 QQ 限流/缺曲；
    网易云垫底（缺版权歌手会混入翻唱，但翻唱有时也是用户想要的版本）。
    /api/song 和 /api/search 共用这一份逻辑。
    """
    out, seen = [], set()

    def push(nm, arts, alb, dur, sid, amid, src, pic="", extra=None):
        key = (nm or "").strip()
        if not key or key in seen:
            return
        seen.add(key)
        row = {"id": sid, "name": nm, "artist": arts,
               "album": alb, "dur": dur, "source": src,
               "albummid": amid,
               "pic": (cover_url_q(amid) if src == "qq"
                       else (pic if src == "kugou" else cover_url(pic, 800)))}
        if extra:
            row.update(extra)
        out.append(row)

    # QQ 音乐排前面：版权曲目（周杰伦等）只有这里有，用户多半要点它
    if mode in ("auto", "qq"):
        try:
            for s in (qq_request.result() if qq_request else search_song_q(name, 15)):
                push(s.get("songname"),
                     "/".join(x.get("name", "?") for x in (s.get("singer") or [])),
                     s.get("albumname") or "",
                     fmt_dur((s.get("interval") or 0) * 1000),
                     s.get("songid"), s.get("albummid") or "", "qq")
        except Exception as e:
            print(f"[qq search] {type(e).__name__}: {e}")

    if mode in ("auto", "kugou"):
        try:
            for s in search_song_kg(name, 15):
                # 酷狗搜索结果没有封面直链，生成时再按 album_id 懒解析，
                # 不能在这里逐条打专辑接口 —— 联想框每敲一个字都会调到这里。
                push(s["name"], s["artists"], s["album"],
                     fmt_dur(s["dur_ms"]), s["id"], "", "kugou", "",
                     extra={"albumId": s.get("album_id")})
        except Exception as e:
            print(f"[kugou search] {type(e).__name__}: {e}")

    if mode in ("auto", "163"):
        try:
            res = search(name, "song", 20)
            rows = [s for s in (res.get("songs") or [])[:20]
                    if (s.get("name") or "").strip() not in seen]
            ids = [s["id"] for s in rows if s.get("id") and not (s.get("album") or {}).get("picUrl")]
            covers = {}
            if ids:
                detail = get_json(f"{API}/song/detail/", {"ids": json.dumps(ids)}, retry=1, timeout=4)
                covers = {s.get("id"): (s.get("album") or {}).get("picUrl", "")
                          for s in detail.get("songs", [])}
            for s in rows:
                pic = (s.get("album") or {}).get("picUrl") or covers.get(s.get("id"), "")
                arts = "/".join(x.get("name", "?") for x in s.get("artists", []))
                push(s.get("name"), arts,
                     (s.get("album") or {}).get("name", ""),
                     fmt_dur(s.get("duration") or 0),
                     s.get("id"), "", "163",
                     pic)
        except Exception as e:
            print(f"[163 search] {type(e).__name__}: {e}")

    return out[:30]


def multi_search_artists(name, qq_request=None):
    """歌手候选：QQ（从单曲结果的 singer 数组投票）→ 酷狗 → 网易云。

    QQ 没有可用的歌手搜索接口，只能从歌曲结果里挑；酷狗有独立歌手搜索；
    网易云的 artist 搜索补最后一批。同名去重，精确命中排最前。
    """
    cands, seen = [], set()

    def add(nm, extra):
        nm = (nm or "").strip()
        if not nm or nm in seen:
            return
        seen.add(nm)
        row = {"name": nm}
        row.update(extra)
        cands.append(row)

    try:
        votes = {}
        for s in (qq_request.result() if qq_request else search_song_q(name, 15)):
            for sg in (s.get("singer") or []):
                nm = (sg.get("name") or "").strip()
                mid = sg.get("mid")
                if not nm or not mid:
                    continue
                v = votes.setdefault(mid, {"name": nm, "w": 0})
                v["w"] += 10 if nm == name else (2 if (name in nm or nm in name) else 1)
        for mid, v in sorted(votes.items(), key=lambda kv: -kv[1]["w"])[:5]:
            add(v["name"], {"source": "qq", "mid": mid})
    except Exception as e:
        print(f"[qq artist] {type(e).__name__}: {e}")

    try:
        kg_rows = search_singer_kg(name, 20)
        # 酷狗歌手搜索是模糊匹配，会混进大量"XX周杰伦"式蹭名歌手，
        # 只保留与查询词有包含关系的，避免候选区被垃圾填满。
        fuzzy = [r for r in kg_rows
                 if r["name"] == name or name in r["name"] or r["name"] in name]
        for r in fuzzy[:4]:
            add(r["name"], {"source": "kugou", "id": r["id"]})
    except Exception as e:
        print(f"[kugou artist] {type(e).__name__}: {e}")

    try:
        res = search(name, "artist", 8)
        for a in (res.get("artists") or [])[:8]:
            add(a.get("name"), {"source": "163", "id": a.get("id"),
                                "pic": cover_url(a.get("img1v1Url") or "", 300)})
    except Exception as e:
        print(f"[163 artist] {type(e).__name__}: {e}")

    # 精确命中（用户输的就是歌手名）排最前，其余保持各源顺序
    cands.sort(key=lambda c: 0 if c["name"] == name else 1)
    return cands[:8]


def multi_search_albums(name):
    """专辑多平台聚合搜索：QQ → 酷狗 → 网易云，同名去重，来源打标。

    搜索框提示词写着「搜专辑」，此前实际没有专辑通道；这里补上。
    封面直接给可访问的直链（QQ 由 albummid 拼 URL，酷狗搜索结果自带，
    网易云 picUrl 现成），前端联想框可以直接缩略图展示。
    """
    key = (name or "").strip()
    out, seen = [], set()

    def push(nm, singer, src, aid, pic, date="", count=0, extra=None):
        nm = (nm or "").strip()
        row_key = (nm, (singer or "").split("/")[0].strip())
        if not nm or row_key in seen:
            return
        seen.add(row_key)
        row = {"id": aid, "name": nm, "singer": singer or "",
               "source": src, "pic": pic or "", "date": date,
               "count": count}
        if extra:
            row.update(extra)
        out.append(row)

    try:
        for a in search_album_q(key, 8):
            push(a.get("albumname"), a.get("singer"), "qq",
                 a.get("albummid"), cover_url_q(a.get("albummid") or ""),
                 a.get("date") or "", a.get("count") or 0,
                 extra={"albummid": a.get("albummid") or ""})
    except Exception as e:
        print(f"[qq album] {type(e).__name__}: {e}")

    try:
        for a in search_album_kg(key, 8):
            push(a["name"], a["singer"], "kugou", a["id"], a["pic"],
                 a["date"], a["count"])
    except Exception as e:
        print(f"[kugou album] {type(e).__name__}: {e}")

    try:
        res = search(key, "album", 10)
        for a in (res.get("albums") or [])[:10]:
            push(a.get("name"), (a.get("artist") or {}).get("name") or "",
                 "163", a.get("id"), cover_url(a.get("picUrl") or "", 800),
                 (a.get("publishTime") or "")[:10])
    except Exception as e:
        print(f"[163 album] {type(e).__name__}: {e}")

    return out[:12]



_artist_album_fetchers = ThreadPoolExecutor(max_workers=4, thread_name_prefix="artist-albums")

def artist_album_results(name):
    out = {"albumList": [], "albumError": ""}
    ab_ok, ab_why = album_ready()
    if not ab_ok:
        out["albumError"] = ab_why
    else:
        try:
            # plan_albums 自己解析歌手（网易云 search + artist_albums），
            # 与上面 pick_source 那条**互不依赖** —— 所以热门走了 QQ
            # 音乐也不影响这里，反过来也是。这正是「部分成功」的基础。
            _ar2, albs = ALBUM.plan_albums(name, album_limit({}))
            if albs:
                out["albumList"] = [album_brief(a) for a in albs]
                # 以**实际拿到的**张数覆盖 albumSize：专辑墙到时候真出
                # 多少张，前端提前显示的就该是多少张（可能有同名去重）。
                out["albumCount"] = len(albs)
            else:
                out["albumError"] = "这位歌手没有可用的专辑封面"
        except Exception as e:
            # 接口抽风 / 超时 / 字段缺失 —— 一律降级成「专辑这次没拉到」，
            # 绝不把整个查询变成 404。用户还能照常取热门出图。
            slog("WARN", f"artist/{name} albums: {type(e).__name__}: {e}")
            out["albumError"] = f"{type(e).__name__}: {e}"
    return out

def _tracklist_pool(raw):
    """专辑详情页「勾选批量制作」：前端送来的曲目整包 → render_song 可用的池。

    前端行数据是 /api/album_songs 的形状（artist 字符串、dur 是 mm:ss 文本），
    这里统一收敛成内部规范（artists 字符串、dur_ms 毫秒数），缺时长的按 0 处理。
    """
    pool = []
    for s in raw if isinstance(raw, list) else []:
        if not isinstance(s, dict):
            continue
        name = (s.get("name") or "").strip()
        if not name:
            continue
        dur_ms = s.get("dur_ms")
        if not dur_ms:
            parts = [p for p in str(s.get("dur") or "").strip().split(":") if p != ""]
            try:
                if len(parts) == 2:
                    dur_ms = (int(parts[0]) * 60 + int(parts[1])) * 1000
                elif len(parts) == 3:
                    dur_ms = (int(parts[0]) * 3600 + int(parts[1]) * 60 + int(parts[2])) * 1000
            except Exception:
                dur_ms = 0
        pool.append({
            "id": s.get("id"),
            "name": name,
            "no": s.get("no") or 0,
            "dur_ms": int(dur_ms or 0),
            "artists": s.get("artists") or s.get("artist") or "",
            "album": s.get("album") or "",
            "pic": s.get("pic") or "",
            "source": s.get("source") or "",
        })
    return pool


def run_artist(job, opt):
    artist = (opt.get("artist") or "").strip()
    want = int(opt["top"])
    mode = opt.get("source", "auto") or "auto"
    log(job, f"搜索歌手：{artist}")

    # 勾选批量制作（专辑详情页复选框）：曲目已由前端定死，跳过搜索直接逐首制作。
    if isinstance(opt.get("trackList"), list) and opt["trackList"]:
        pool = _tracklist_pool(opt["trackList"])
        if not pool:
            return fail(job, "勾选的曲目没有可用数据")
        src_used = (pool[0].get("source") or "").strip() \
                   or opt.get("trackSource") or "163"
        opt["_src"] = src_used
        name = artist or (pool[0].get("artists") or "").split("/")[0].strip() or "勾选曲目"
        job["title"] = f"{name} · 勾选{len(pool)}首"
        log(job, f"勾选批量制作：{len(pool)} 首（使用前端勾选结果，不再搜索）")
        job["total"] = len(pool)

        rank = 0
        for s in pool:
            job["phase"] = f"第 {rank + 1}/{len(pool)} 首"
            item, why = render_song(job, s, rank + 1, opt)
            if item is None:
                log(job, f"跳过「{s['name']}」：{why}", "warn")
                job["skipped"].append(f"{s['name']}（{why}）")
                continue
            rank += 1
            job["items"].append(item)
            job["done"] = rank
            time.sleep(0.2)
        if rank == 0:
            return fail(job, "勾选的曲目都没有可用封面")
        return finish(job, job["items"], name, f"勾选{len(job['items'])}首", src_used)

    src_used, ar, pool, notes = pick_source(artist, mode, want + 25)
    for nt in notes:
        if nt.startswith("⚠"):
            log(job, nt, "warn")
        else:
            log(job, nt)
    if not pool or not ar:
        why = "；".join(notes) if notes else "两个数据源都没有返回可用歌曲"
        return fail(job, f"没有拿到「{artist}」的可用歌曲：{why}")

    opt["_src"] = src_used
    name = ar.get("name", artist)
    src_tag = {"qq": "QQ音乐", "163": "网易云", "kugou": "酷狗音乐"}.get(src_used, src_used)
    job["title"] = f"{name} · 热门前{want}首"
    log(job, f"歌手 {name}（id={ar.get('id')}）· 数据源 {src_tag}，"
             f"备用池 {len(pool)} 首，目标 {want} 首（无封面自动跳过补位）")
    job["total"] = want

    rank = 0
    seen = set()
    for s in pool:
        if rank >= want:
            break
        if opt.get("dedupe", True) and s["name"] in seen:
            log(job, f"跳过「{s['name']}」：同名重复版本", "warn")
            job["skipped"].append(f"{s['name']}（重复版本）")
            continue
        job["phase"] = f"第 {rank + 1}/{want} 首"
        item, why = render_song(job, s, rank + 1, opt)
        if item is None:
            log(job, f"跳过「{s['name']}」：{why}", "warn")
            job["skipped"].append(f"{s['name']}（{why}）")
            continue
        rank += 1
        seen.add(s["name"])
        job["items"].append(item)
        job["done"] = rank
        time.sleep(0.2)
    if rank == 0:
        return fail(job, "该歌手所有热门歌曲都没有可用封面")
    finish(job, job["items"], name, f"热门前{len(job['items'])}首", src_used)


def run_song(job, opt):
    kw = (opt.get("song") or "").strip()
    log(job, f"搜索单曲：{kw}")
    job["total"] = 1

    # 已明确点选的歌曲必须按 ID 制作，不能再搜索后取第一首或同专辑的另一首。
    selected = opt.get("selectedSong")
    if opt.get("songId") and isinstance(selected, dict):
        src = opt.get("songSource")
        if src == "qq" and opt.get("albummid"):
            duration = str(selected.get("dur") or "0:00").split(":")
            try:
                ms = (int(duration[-2]) * 60 + int(duration[-1])) * 1000
            except (ValueError, IndexError):
                ms = 0
            one = {"id": opt["songId"], "name": selected.get("name") or kw,
                   "artists": selected.get("artist") or "", "album": selected.get("album") or "",
                   "pic": opt["albummid"], "dur_ms": ms}
        elif src == "163" and str(selected.get("pic") or "").startswith(("https://", "http://")):
            duration = str(selected.get("dur") or "0:00").split(":")
            try:
                ms = (int(duration[-2]) * 60 + int(duration[-1])) * 1000
            except (ValueError, IndexError):
                ms = 0
            one = {"id": opt["songId"], "name": selected.get("name") or kw,
                   "artists": selected.get("artist") or "", "album": selected.get("album") or "",
                   "pic": selected["pic"], "dur_ms": ms}
        elif src == "kugou":
            # 酷狗点选：封面不在搜索结果里（搜索阶段不解析，避免每敲一个字
            # 就打一串专辑接口），生成时按 album_id 查一次专辑直链。
            duration = str(selected.get("dur") or "0:00").split(":")
            try:
                ms = (int(duration[-2]) * 60 + int(duration[-1])) * 1000
            except (ValueError, IndexError):
                ms = 0
            pic = str(selected.get("pic") or "")
            if not pic.startswith(("https://", "http://")):
                pic = kugou_cover_url(opt.get("kugouAlbumId"))
            one = {"id": opt["songId"], "name": selected.get("name") or kw,
                   "artists": selected.get("artist") or "", "album": selected.get("album") or "",
                   "pic": pic, "dur_ms": ms}
        else:
            sid = int(opt["songId"])
            detail = get_json(f"{API}/song/detail/", {"id": sid, "ids": json.dumps([sid])})
            exact = next((s for s in detail.get("songs", []) if str(s.get("id")) == str(sid)), None)
            if not exact:
                return fail(job, "选中歌曲的详情暂不可用，请重试")
            one, src = norm(exact), "163"
        opt["_src"] = src
        item, why = render_song(job, one, 1, opt)
        if item is None:
            return fail(job, f"选中歌曲出图失败：{why}")
        job["items"].append(item)
        job["done"] = 1
        job["title"] = f"{one['name']} — {one['artists']}"
        finish(job, job["items"], one["name"], "30×50mm", src)
        return

    # ---- QQ 源：前端点选时就带回了 albummid，直接走腾讯版权曲目 ----
    amid = (opt.get("albummid") or "").strip()
    if amid:
        log(job, "数据源 QQ音乐（腾讯版权）")
        one = None
        try:
            for s in search_song_q(kw, 20):
                if (s.get("albummid") or "") == amid:
                    one = {
                        "id": s.get("songid"),
                        "name": s.get("songname") or kw,
                        "artists": "/".join(x.get("name", "?")
                                            for x in (s.get("singer") or [])),
                        "album": s.get("albumname") or "",
                        "pic": amid,
                        "dur_ms": (s.get("interval") or 0) * 1000,
                    }
                    break
        except Exception as e:
            log(job, f"QQ 曲目信息查询失败：{type(e).__name__}", "warn")
        if one is None:      # 兜底：只靠 albummid 也能出图
            one = {"id": opt.get("songId"), "name": kw, "artists": "",
                   "album": "", "pic": amid, "dur_ms": 0}
        opt["_src"] = "qq"
        job["phase"] = f"合成《{one['name']}》"
        item, why = render_song(job, one, 1, opt)
        if item is None:
            return fail(job, f"「{one['name']}」出图失败：{why}")
        job["items"].append(item)
        job["done"] = 1
        job["title"] = f"{one['name']} — {one['artists']}".strip(" —")
        finish(job, job["items"], one["name"], "30×50mm", "qq")
        return

    res = search(kw, "song", 20)
    songs = res.get("songs") or []
    if not songs:
        return fail(job, f"没搜到「{kw}」")
    pick = int(opt.get("pick") or 0)
    songs = songs[pick:pick + 25] if pick else songs
    opt["_src"] = "163"
    for s in songs:
        one = norm(s)
        # 搜索接口只给 album.picId, 没有 picUrl, 必须补查一次 song/detail
        if not one["pic"]:
            one["pic"] = resolve_picurl(s)
            log(job, f"解析封面地址 [{one['name']}] "
                     f"{'成功' if one['pic'] else '失败'}")
        job["phase"] = f"合成《{one['name']}》"
        item, why = render_song(job, one, 1, opt)
        if item is None:
            job["skipped"].append(f"{one['name']}（{why}）")
            log(job, f"跳过「{one['name']}」：{why}", "warn")
            continue
        job["items"].append(item)
        job["done"] = 1
        job["title"] = f"{one['name']} — {one['artists']}"
        break
    if not job["items"]:
        return fail(job, "候选歌曲都没有可用封面，换个关键词试试")
    finish(job, job["items"], job["items"][0]["name"], "30×50mm", "163")


def run_album(job, opt):
    """专辑全集：搜索歌手 → 抓其**全部专辑**（封面母版 + 专辑卡 + 专辑墙）。

    这一模式**不产出播放界面**（item 里没有 playerPath）——
    finish() 里所有"按 playerPath 出总览"的分支都必须能容忍这一点。
    """
    artist = (opt.get("artist") or "").strip()
    ok, why = album_ready()
    if not ok:
        return fail(job, why)
    log(job, f"搜索歌手：{artist}")
    job["total"] = 0            # 专辑数要等接口回来才知道

    want_card = bool(opt.get("albumCard", True))
    want_wall = bool(opt.get("albumWall", True))
    limit = album_limit(opt)
    csize = album_card_size(opt)

    def on_item(it):
        item = {
            "rank": it["rank"], "name": it["name"], "artist": it["artist"],
            "album": "", "dur": "", "comments": None,
            "date": it["date"], "tracks": it["tracks"],
            "type": it["type"], "company": it["company"],
            "albumUrl": url_of(job, os.path.relpath(it["albumPath"], job["dir"])),
            "cardUrl": (url_of(job, os.path.relpath(it["cardPath"], job["dir"]))
                        if it.get("cardPath") else None),
            "albumPath": it["albumPath"],
            "cardPath": it.get("cardPath"),
        }
        job["items"].append(item)
        job["done"] = len(job["items"])

    def lg(msg, level="info"):
        log(job, msg, "warn" if level == "warn" else ("err" if level == "err"
                                                      else ("ok" if level == "ok" else "info")))

    job["phase"] = "抓取专辑列表"
    log(job, "正在拉取专辑列表…（网易云偶发限流，可能要等十几秒）")
    try:
        res = ALBUM.build_all(artist, job["dir"], card=want_card, wall=want_wall,
                              card_size=csize, limit=limit, log=lg, on_item=on_item)
    except Exception as e:
        log(job, traceback.format_exc()[-900:], "err")
        return fail(job, f"{type(e).__name__}: {e}")

    if not res.get("ok"):
        return fail(job, f"没有拿到「{artist}」的专辑：{res.get('error')}")

    job["total"] = len(job["items"])
    job["done"] = len(job["items"])
    job["title"] = f"{res.get('artist') or artist} · 专辑全集"
    if res.get("wall"):
        job["albumWall"] = url_of(job, os.path.relpath(res["wall"], job["dir"]))
        job["albumWallFile"] = _rel(job, res["wall"])
    finish(job, job["items"], res.get("artist") or artist, "专辑全集", "163")


# ---------------------------------------------------------------- 打包

PRODUCT_ZIP_FORMATS = {"product-source", "product-4k"}
PRODUCT_ENCODE_LOCK = threading.Lock()


def build_zip(dirpath, title, image_format="jpg", destination=None):
    """把任务目录打成 ZIP。

    参数是 (目录, 标题) 而不是 job 对象 —— 这样**重启后**（内存里没有 job 了）
    也能用 meta.json 里的标题重建 ZIP，作品库的"重下"才有得下载。
    """
    if image_format not in PRODUCT_ZIP_FORMATS and image_format not in ("jpg", "png", "original"):
        image_format = "jpg"
    product_only = image_format in PRODUCT_ZIP_FORMATS
    zpath = destination or os.path.join(dirpath, f"{safe_name(title or '作品')}-{image_format}.zip")
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as z:
        written = set()
        def add_file(path, name, format_override=None, product=False):
            ext = os.path.splitext(name)[1].lower()
            if product_only:
                if not product or image_format == "product-source" or ext not in (".jpg", ".jpeg", ".png", ".webp"):
                    z.write(path, name)
                    return
                target = os.path.splitext(name)[0] + ".jpg"
                if target in written:
                    return
                png = os.path.splitext(path)[0] + ".png"
                if os.path.isfile(png):
                    path = png
                with PRODUCT_ENCODE_LOCK:
                    rendered = encode_product_jpeg(path)
                z.writestr(target, rendered)
                written.add(target)
                return
            fmt = format_override or image_format
            if fmt != "original" and ext in (".jpg", ".jpeg", ".png"):
                target = os.path.splitext(name)[0] + "." + fmt
                if target in written:
                    return
                # Prefer lossless source when the renderer produced both formats.
                lossless = os.path.splitext(path)[0] + ".png"
                source = lossless if os.path.isfile(lossless) else path
                with Image.open(source) as im:
                    dpi = im.info.get("dpi", (300, 300))
                    out = io.BytesIO()
                    if fmt == "jpg":
                        rgba = im.convert("RGBA")
                        rgb = Image.new("RGB", im.size, "white")
                        rgb.paste(rgba, mask=rgba.getchannel("A"))
                        rgb.save(out, "JPEG", quality=98, subsampling=0, dpi=dpi)
                    else:
                        im.save(out, "PNG", dpi=dpi)
                    z.writestr(target, out.getvalue())
                written.add(target)
            else:
                z.write(path, name)
        folders = {
            "covers": "歌曲封面", "players": "播放界面", "print": "打印文件",
            "keychain": "钥匙扣商品图", "vinyl": "黑胶播放图", "shop": "白底与透明底商品图",
            "albums": "专辑封面", "album_cards": "专辑卡",
        }
        for sub, label in folders.items():
            d = os.path.join(dirpath, sub)
            if not os.path.isdir(d):
                continue
            for f in sorted(os.listdir(d)):
                if f.startswith("_probe"):
                    continue
                add_file(os.path.join(d, f), f"{label}/{f}", "jpg" if sub == "print" else None,
                         product=sub in ("keychain", "shop", "vinyl"))
        # 总览类文件都在任务根目录（总览.jpg / 总览-钥匙扣.jpg / 总览-商品图-*.jpg|png）
        for f in sorted(os.listdir(dirpath)):
            if f.startswith("总览") and f.lower().endswith((".jpg", ".png")):
                add_file(os.path.join(dirpath, f), f, product=f.startswith(("总览-钥匙扣", "总览-商品图", "总览-黑胶")))
        # 专辑模式：albums.json 是专辑清单（含日期/曲目数/类别），
        # 带上它才能离线用 `make_album.py --batch` 重出，别漏。
        aj = os.path.join(dirpath, "albums.json")
        if os.path.exists(aj):
            z.write(aj, "albums.json")
    return zpath


# ---------------------------------------------------------------- HTTP

class Handler(BaseHTTPRequestHandler):
    server_version = "MinuetWorkbench/1.0"
    protocol_version = "HTTP/1.1"
    _sent = False          # 本次请求是否已发出响应头（_json/_file 会置 True）

    def log_message(self, *a):
        pass

    def send_error(self, code, message=None, explain=None):
        """默认实现会返回一段 HTML 错误页 → 前端 `r.json()` 解析失败，
        只能得到「返回不是合法 JSON」这种毫无信息量的提示。
        统一改成 JSON，并且**明确带出 HTTP 状态码**，便于一眼定位。"""
        self.close_connection = True
        try:
            default = self.responses.get(code, ("", ""))[0]
            return self._json({"error": message or default or f"HTTP {code}",
                               "code": code}, code)
        except Exception:
            pass

    # ---------- 工具 ----------
    def _cors(self):
        """允许页面从任意来源调用本服务。

        页面可能不是从 http://127.0.0.1:8765 打开的：可能是编辑器/预览面板
        里的中间层地址，也可能是直接双击 index.html（file://，其 Origin 为
        "null"）。这些情况下相对路径 /api/... 会打到错误的服务器上，浏览器
        回一个空的 404，前端只能看到「非 JSON 内容」。放行跨来源后，前端就
        能用绝对地址 http://127.0.0.1:8765 直连真正的后端。
        服务只监听回环地址，不对外暴露，因此放开来源是安全的。"""
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Max-Age", "86400")
        # Chrome 的 Private Network Access：从非本地来源的页面访问 127.0.0.1
        # 时，预检必须显式放行，否则请求会被浏览器拦掉。
        self.send_header("Access-Control-Allow-Private-Network", "true")

    def _json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        if self.close_connection:
            self.send_header("Connection", "close")
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self._cors()
        self.end_headers()
        self._sent = True
        self.wfile.write(body)

    def _file(self, path, name=None, code=200):
        if not os.path.isfile(path):
            return self._json({"error": "not found"}, 404)
        ext = os.path.splitext(path)[1].lower()
        size = os.path.getsize(path)
        self.send_response(code)
        self.send_header("Content-Type", MIME.get(ext, "application/octet-stream"))
        self.send_header("Content-Length", str(size))
        # 页面绝不能缓存：否则浏览器可能拿旧界面去调新接口，
        # 表现就是「莫名其妙的报错」，排查成本极高。
        self.send_header("Cache-Control", "no-store, must-revalidate")
        self._cors()
        if name:
            self.send_header(
                "Content-Disposition",
                "attachment; filename*=UTF-8''" + quote(name))
        self.end_headers()
        self._sent = True
        with open(path, "rb") as f:
            while True:
                chunk = f.read(262144)
                if not chunk:
                    break
                self.wfile.write(chunk)

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(n) if n else b""

    def _prepare_product_archive(self, name):
        host = self.headers.get("Host", "")
        origin = self.headers.get("Origin")
        if not host or origin not in ("http://" + host, "https://" + host):
            self.close_connection = True
            return self._json({"error": "请在工作台页面内下载商品图"}, 403)
        size = int(self.headers.get("Content-Length") or 0)
        if not 22 <= size <= MAX_PRODUCT_ARCHIVE_BYTES:
            self.close_connection = True
            return self._json({"error": "ZIP 文件大小超出范围"}, 413)
        if self.headers.get("Content-Type") != "application/zip":
            self.close_connection = True
            return self._json({"error": "下载请求缺少 ZIP"}, 400)
        folder = os.path.join(OUT_ROOT, "_product_downloads")
        os.makedirs(folder, exist_ok=True)
        cutoff = time.time() - 24 * 60 * 60
        with os.scandir(folder) as entries:
            for entry in entries:
                try:
                    if entry.is_file() and entry.stat().st_mtime < cutoff:
                        os.unlink(entry.path)
                except OSError:
                    pass
        token = uuid.uuid4().hex
        path = os.path.join(folder, token + ".zip")
        upload = path + ".part"
        try:
            save_product_archive(size, self.rfile, upload)
            os.replace(upload, path)
        except ValueError as exc:
            self.close_connection = True
            return self._json({"error": str(exc)}, 400)
        finally:
            if os.path.isfile(upload):
                os.unlink(upload)
        return self._json({"url": "/api/product-download?archive=" + token + "&name=" + quote(name)})

    # ---------- OPTIONS（跨来源预检） ----------
    def do_OPTIONS(self):
        self._sent = False
        u = urlparse(self.path)
        if PLAYER.handle(self, u.path, parse_qs(u.query), "OPTIONS"):
            return
        try:
            self.send_response(204)
            self.send_header("Content-Length", "0")
            self._cors()
            self.end_headers()
            self._sent = True
        except Exception:
            pass

    def do_DELETE(self):
        self._sent = False
        u = urlparse(self.path)
        if not PLAYER.handle(self, u.path, parse_qs(u.query), "DELETE"):
            self.send_error(501)

    # ---------- GET ----------
    def do_GET(self):
        self._sent = False
        u = urlparse(self.path)
        p, q = u.path, parse_qs(u.query)
        if PLAYER.handle(self, p, q, "GET"):
            return
        # 轮询与静态资源太吵，不记；其余请求留痕，便于事后复盘。
        # 带上 UA 与 Referer：排查「请求到底从哪个页面发出来的」时，
        # 这两个头是唯一能把源头钉死的证据（页面 origin 一看 Referer 就清楚）。
        if p not in ("/api/state", "/favicon.ico") and not p.startswith("/assets/"):
            _ua = (self.headers.get("User-Agent") or "")[:70]
            _rf = (self.headers.get("Referer") or "")[:90]
            slog("REQ", "GET %s | UA=%s | REF=%s"
                 % (self.path[:110], _ua, _rf))
        try:
            if p == "/api/product-download":
                token = (q.get("archive") or [""])[0]
                if len(token) != 32 or any(c not in "0123456789abcdef" for c in token):
                    return self._json({"error": "下载文件不存在"}, 404)
                name = (q.get("name") or ["商品图.zip"])[0]
                if (not name.lower().endswith(".zip") or len(name) > 160 or
                        not name.isprintable() or any(c in name for c in '/\\:*?"<>|')):
                    name = "商品图.zip"
                path = os.path.join(OUT_ROOT, "_product_downloads", token + ".zip")
                return self._file(path, name=name)
            if DESIGN.handle(self, p, q, "GET"):
                return
            # 注：/packaging 与 /api/packaging/* 已按用户要求断开（包装工坊是独立工作台）
            if p in ("/design", "/design.html"):
                return self._file(os.path.join(HERE, "design.html"))
            if p in ("/mini-mockup", "/mini-mockup/", "/mini-mockup/index.html"):
                return self._file(os.path.join(HERE, "mini-mockup", "index.html"))
            if p.startswith("/mini-mockup/"):
                base = os.path.realpath(os.path.join(HERE, "mini-mockup"))
                target = os.path.realpath(os.path.join(base, unquote(p[len("/mini-mockup/"):])))
                if not target.startswith(base + os.sep) or not os.path.isfile(target):
                    return self._json({"error": "not found"}, 404)
                return self._file(target)
            if p in ("/mini3d", "/mini3d/", "/mini3d/index.html"):
                return self._file(os.path.join(HERE, "mini3d", "index.html"))
            for mini3d_dir in ("assets", "reference"):
                prefix = "/mini3d/" + mini3d_dir + "/"
                if p.startswith(prefix):
                    base = os.path.realpath(os.path.join(HERE, "mini3d", mini3d_dir))
                    target = os.path.realpath(os.path.join(base, unquote(p[len(prefix):])))
                    if not target.startswith(base + os.sep) or not os.path.isfile(target):
                        return self._json({"error": "not found"}, 404)
                    return self._file(target)
            if p == "/api/ping":
                kc_ok, kc_why = keychain_ready()
                sh_ok, sh_why = shop_ready()
                vn_ok, vn_why = vinyl_ready()
                ab_ok, ab_why = album_ready()
                return self._json({"ok": True, "app": APP_ID, "version": VERSION,
                                   "pid": os.getpid(), "port": self.server.server_port,
                                   "keychain": kc_ok, "keychainWhy": kc_why,
                                   "shop": sh_ok, "shopWhy": sh_why,
                                   "vinyl": vn_ok, "vinylWhy": vn_why,
                                   "vinylWidths": list(VINYL_WIDTHS),
                                   "playerSkinRendering": True,
                                   "playerThemeLayouts": True,
                                   "playerThemeCount": renderable_style_count(),
                                   "adaptivePlayerControls": True,
                                   "defaultPlayerIconRefresh": True,
                                   "productExportFormats": ["4k"],
                                   "album": ab_ok, "albumWhy": ab_why,
                                   "albumSizes": list(getattr(ALBUM, "CARD_SIZES",
                                                              (1200, 1500, 2000)))
                                                  if ab_ok else [],
                                   "shopPresets": (shop_presets() if sh_ok else []),
                                   "shopStyles": (shop_styles() if sh_ok else [])})
            if p in ("/", "/index.html"):
                return self._file(os.path.join(HERE, "index.html"))
            if p in ("/artist-browser.js", "/artist-browser.css", "/studio-glass.js", "/studio-glass.css", "/design-glass.css", "/design-glass.js", "/glass-tokens.css", "/theme-sync.js", "/player-glass.css", "/player-glass.js", "/player-immersive.css", "/player-immersive.js", "/player-audiofx.js", "/player-library.js"):
                return self._file(os.path.join(HERE, p[1:]))
            if p in ("/keychain-overlay/keychain_overlay.png", "/keychain-overlay/clear_square_ring_overlay.png"):
                return self._file(os.path.join(ROOT, "assets", "keychain", os.path.basename(p)))
            if p == "/favicon.ico":
                return self._json({}, 404)

            # 工作台内置的开源字体也供浏览器字体选择器使用；只允许访问
            # assets/fonts 目录，不能借 URL 读取项目中的其他文件。
            if p.startswith("/font-library/"):
                rel = unquote(p[len("/font-library/"):])
                base = os.path.realpath(os.path.join(ROOT, "assets", "fonts"))
                target = os.path.realpath(os.path.join(base, rel))
                if not target.startswith(base + os.sep) or not os.path.isfile(target):
                    return self._json({"error": "not found"}, 404)
                return self._file(target)

            # 用户的个人授权字体只存在于当前 Windows 用户目录，供本机预览和出图；
            # 目录不在仓库中，也不会进入任何导出或上传流程。
            if p.startswith("/private-font-library/"):
                rel = unquote(p[len("/private-font-library/"):])
                base = os.path.realpath(str(DSDESIGN.TYPO.private_font_dir()))
                target = os.path.realpath(os.path.join(base, rel))
                if not target.startswith(base + os.sep) or not os.path.isfile(target):
                    return self._json({"error": "not found"}, 404)
                return self._file(target)

            if p.startswith("/assets/"):
                rest = unquote(p[len("/assets/"):])
                jid, _, rel = rest.partition("/")
                job = JOBS.get(jid)
                if job:
                    base = job["dir"]
                else:
                    # 🔴 重启后 JOBS 是空的，但磁盘上的作品还在。以前这里直接 404，
                    #    结果"作品库回看"根本看不到图 —— 历史任务必须也放行。
                    base = jobs_dir_of(jid)
                    if not base:
                        return self._json({"error": "job not found"}, 404)
                base = os.path.realpath(base)
                target = os.path.realpath(os.path.join(base, rel))
                # ⚠️ 必须带上 os.sep 比较：否则 base=…\job123 时，兄弟目录 …\job1234
                #    里的文件也满足 startswith → 前缀绕过。
                if target != base and not target.startswith(base + os.sep):
                    return self._json({"error": "forbidden"}, 403)
                # meta.json / *.tmp 是内部产物（含标题、歌手、选项、相对路径），
                # 只给后端自己用，不该当成素材被下载出去。
                low = os.path.basename(target).lower()
                if low == META_NAME or low.endswith(".tmp"):
                    return self._json({"error": "forbidden"}, 403)
                dl = (q.get("dl") or ["0"])[0] == "1"
                return self._file(target,
                                  name=os.path.basename(target) if dl else None)

            if p in ("/api/artist/profile", "/api/artist/works"):
                try:
                    if p.endswith("profile"):
                        result = artist_catalog.profile((q.get("name") or [""])[0])
                    else:
                        result = artist_catalog.works(
                            (q.get("id") or ["0"])[0],
                            (q.get("role") or ["1"])[0],
                            (q.get("limit") or ["50"])[0],
                            (q.get("offset") or ["0"])[0])
                    return self._json(result)
                except (ValueError, TypeError):
                    return self._json({"error": "歌手或分页参数无效"}, 400)
                except Exception as exc:
                    slog("WARN", f"artist catalog: {type(exc).__name__}: {exc}")
                    return self._json({"error": "音乐资料暂时未能加载，请稍后重试"}, 502)

            if p == "/api/artist":
                name = (q.get("name") or [""])[0].strip()
                if not name:
                    return self._json({"error": "缺少歌手名"}, 400)
                mode = (q.get("source") or ["auto"])[0]
                album_request = None
                if (q.get("albums") or ["0"])[0] == "1":
                    album_request = _artist_album_fetchers.submit(artist_album_results, name)
                src, ar, pool, notes = pick_source(name, mode, 30)
                if not pool or not ar:
                    # 把 notes 里的真实原因带出去：是接口挂了还是真没这位歌手，
                    # 用户需要知道区别，否则只会看到一句含糊的「没找到」。
                    why = "；".join(n.lstrip("⚠ ") for n in notes) or "两个数据源都没有结果"
                    slog("WARN", f"artist/{name}: {why}")
                    return self._json({"error": f"{name}：{why}", "notes": notes}, 404)
                out = {
                    "artist": {
                        "id": ar.get("id"), "name": ar.get("name"),
                        # 🔴 这个 albums 是**张数**（数字），跟下面 albumList（数组）
                        #    不是一个东西，别合并别改名。
                        "albums": ar.get("albumSize") or 0,
                        "pic": ar.get("picUrl") or ar.get("img1v1Url") or "",
                    },
                    "source": src,
                    "notes": notes,
                    "songs": [{
                        "id": s["id"], "name": s["name"], "artist": s["artists"],
                        "album": s["album"], "dur": fmt_dur(s["dur_ms"]),
                        "source": s.get("_src") or src,
                        # QQ 热门接口给的是 albummid；这里直接转为封面 URL，
                        # 前端点“制作”无需再等一次单曲搜索才显示该曲封面。
                        "pic": (cover_url_q(s.get("pic") or "") if (s.get("_src") or src) == "qq"
                                else ((s.get("pic") or "") if (s.get("_src") or src) in ("migu", "kuwo")
                                      else cover_url(s.get("pic") or "", 800))),
                        "albummid": ((s.get("pic") or "") if (s.get("_src") or src) == "qq" else ""),
                    } for s in pool],
                }
                # albums=1：搜一次歌手，顺手把「全部专辑」也带回来，前端两个出口
                # 就不用让用户再查一遍。三条硬要求见文件头注释。
                if album_request:
                    albums = album_request.result()
                    albums.setdefault("albumCount", int(ar.get("albumSize") or 0))
                    out.update(albums)
                return self._json(out)

            if p == "/api/albums":
                # 专辑全集的「查询」：只拉列表给用户确认，不下载、不出图。
                name = (q.get("name") or [""])[0].strip()
                if not name:
                    return self._json({"error": "缺少歌手名"}, 400)
                ab_ok, ab_why = album_ready()
                if not ab_ok:
                    return self._json({"error": ab_why}, 503)
                try:
                    limit = album_limit({"albumMax": (q.get("limit") or ["0"])[0]})
                except Exception:
                    limit = 0
                try:
                    ar, albs = ALBUM.plan_albums(name, limit)
                except Exception as e:
                    slog("ERROR", f"albums/{name}: {type(e).__name__}: {e}")
                    return self._json({"error": f"查询失败：{type(e).__name__}: {e}"}, 502)
                if not ar:
                    return self._json({"error": f"没搜到歌手「{name}」"}, 404)
                if not albs:
                    return self._json({"error": f"「{ar['name']}」没有可用的专辑封面"}, 404)
                return self._json({
                    "artist": {"id": ar.get("id"), "name": ar.get("name")},
                    "count": len(albs),
                    "albums": [album_brief(a) for a in albs],
                })

            if p == "/api/song":
                name = (q.get("name") or [""])[0].strip()
                if not name:
                    return self._json({"error": "缺少歌名"}, 400)
                mode = (q.get("source") or ["auto"])[0]
                return self._json({"songs": multi_search_songs(name, mode)})

            if p == "/api/search":
                # 统一搜索：单曲（多平台聚合）+ 歌手候选 + 专辑候选。
                # 搜索栏回车/联想走这里 —— 关键词既可能是歌名、歌手名
                # 也可能是专辑名，一次把三类候选都给前端，由用户点选。
                name = (q.get("name") or [""])[0].strip()
                if not name:
                    return self._json({"error": "缺少关键词"}, 400)
                with ThreadPoolExecutor(max_workers=4) as lookups:
                    qq_request = lookups.submit(search_song_q, name, 15)
                    songs_request = lookups.submit(multi_search_songs, name, "auto", qq_request)
                    artists_request = lookups.submit(multi_search_artists, name, qq_request)
                    albums_request = lookups.submit(multi_search_albums, name)
                    songs = songs_request.result()
                    artists = artists_request.result()
                    albums = albums_request.result()
                return self._json({"query": name, "songs": songs,
                                   "artists": artists, "albums": albums})

            if p == "/api/album_songs":
                # 专辑详情页：一张专辑的全部曲目（有多少给多少）。
                # 侧栏点专辑 → 先看曲目清单再决定做哪首/整张设计。
                aid = (q.get("id") or [""])[0].strip()
                if not aid.isdigit():
                    return self._json({"error": "缺少专辑 id"}, 400)
                try:
                    info, songs = album_songs(int(aid))
                except Exception as e:
                    slog("WARN", f"album_songs/{aid}: {type(e).__name__}: {e}")
                    return self._json({"error": f"专辑曲目查询失败：{type(e).__name__}"}, 502)
                if not songs:
                    return self._json({"error": "这张专辑没有可用曲目"}, 404)
                return self._json({
                    "album": {
                        "id": info["id"], "name": info["name"],
                        "pic": cover_url(info["pic"], 1200),
                        "date": info["date"], "company": info["company"],
                        "type": info["type"], "count": len(songs),
                    },
                    "songs": [{
                        "id": s["id"], "name": s["name"], "no": s["no"],
                        "artist": s["artists"], "album": s["album"],
                        "dur": fmt_dur(s["dur_ms"]),
                        "pic": cover_url(s["pic"], 800), "source": "163",
                    } for s in songs],
                })

            if p == "/api/artist_songs":
                # 歌手全部歌曲（网易云 hotSongs，最多 50 首）。
                # 歌手页「载入全部歌曲」按钮用 —— 热门表默认只给 18 首。
                name = (q.get("name") or [""])[0].strip()
                if not name:
                    return self._json({"error": "缺少歌手名"}, 400)
                try:
                    res = search(name, "artist", 5)
                    ars = res.get("artists") or []
                except Exception as e:
                    return self._json({"error": f"歌手解析失败：{type(e).__name__}"}, 502)
                if not ars:
                    return self._json({"error": f"网易云没找到歌手「{name}」"}, 404)
                ar = ars[0]
                try:
                    songs = artist_top_songs(ar["id"], 50)
                except Exception as e:
                    slog("WARN", f"artist_songs/{name}: {type(e).__name__}: {e}")
                    return self._json({"error": "歌曲列表查询失败"}, 502)
                return self._json({
                    "artist": {"id": ar.get("id"), "name": ar.get("name"),
                               "pic": cover_url(ar.get("img1v1Url") or "", 300)},
                    "songs": [{
                        "id": s["id"], "name": s["name"],
                        "artist": s["artists"], "album": s["album"],
                        "dur": fmt_dur(s["dur_ms"]),
                        "pic": cover_url(s["pic"], 800), "source": "163",
                    } for s in songs],
                })

            if p == "/api/state":
                jid = (q.get("id") or [""])[0]
                job = JOBS.get(jid)
                if not job:
                    # 轮询请求平时不记日志（每 0.65 秒一次，太吵）。但「查不到
                    # 任务」是重要异常信号：说明这个页面对应的服务进程已经不在
                    # 了（JOBS 是内存里的表，进程重启即清空）。每个陌生 id 只
                    # 提醒一次，避免刷满日志。
                    if jid not in _MISSING_JOBS:
                        _MISSING_JOBS.add(jid)
                        slog("WARN", "state: 查不到任务 id=%r —— 该页面连的服务"
                                     "进程可能已重启，刷新页面即可" % jid)
                    return self._json({"error": "job not found"}, 404)
                return self._json(snap(job))

            if p == "/api/jobs":
                # 作品库列表：以**磁盘上的 meta.json** 为准，所以重启后依然完整。
                # 两类任务合并成同一条时间线：
                #   · outputs/工作台/     商品图工坊（播放界面/钥匙扣/白底/黑胶/专辑卡…）
                #   · outputs/迷你CD设计/ 迷你CD设计（三件套 + A4 拼版 + PDF）
                cards = [job_card(m) for m in list_meta()]
                taken = set(c["id"] for c in cards)
                # 🔴 读不出来的项目必须**带出到 API**，不能只写日志 ——
                # 只写日志的表现是"作品库少几条"，肉眼永远看不出来。
                #   bad[]     = 迷你CD 项目自己报上来的失败（design_service.list_projects）
                #   skipped[] = 本条合并时被跳过的（目前只有 jid 撞车）
                bad = []
                skipped = []
                try:
                    _pr = DSDESIGN.list_projects(400)
                    for _b in (_pr.get("bad") or []):
                        slog("WARN", "作品库读取迷你CD项目失败 %s: %s"
                             % (_b.get("jid"), _b.get("error")))
                        bad.append({"jid": _b.get("jid"), "error": _b.get("error")})
                    for it in _pr.get("items") or []:
                        if it.get("jid") in taken:
                            # 同名 id 在两个目录里各有一份 —— 绝不合并成一条，
                            # 否则资源地址会指向错的那个；宁可少列一条并留日志。
                            slog("WARN", "作品库 jid 撞车，跳过迷你CD项目 %s" % it.get("jid"))
                            skipped.append({"jid": it.get("jid"),
                                            "why": "jid 与商品图任务撞车"})
                            continue
                        cards.append(design_job_card(it))
                except Exception as e:
                    # 迷你CD 那半边坏了不能把整个作品库拖垮（它自己已尽量不抛）
                    slog("WARN", "作品库合并迷你CD失败 %s: %s" % (type(e).__name__, e))
                    bad.append({"jid": "*", "error": "%s: %s" % (type(e).__name__, e)})
                cards.sort(key=_card_ts, reverse=True)
                return self._json({"jobs": cards, "bad": bad, "skipped": skipped})

            if p == "/api/zip":
                jid = (q.get("id") or [""])[0]
                job = JOBS.get(jid)
                d = job["dir"] if job else jobs_dir_of(jid)
                m = job if job else load_meta(jid) if d else None
                if not d or not m:
                    return self._json({"error": "job not found"}, 404)
                fmt = (q.get("format") or ["jpg"])[0]
                with tempfile.TemporaryDirectory() as scratch:
                    z = build_zip(d, m.get("title"), fmt, os.path.join(scratch, "work.zip"))
                    return self._file(z, name=f"{m.get('title') or '作品'}.zip")

            if p == "/api/jobs/zip":
                # 作品库批量下载：把勾选的多条作品合并成一个大 ZIP 一次下走。
                # 每条先按常规 build_zip 打包（迷你CD 直接用磁盘上现成的 zip），
                # 再逐个塞进合并包，条目名「序号 标题-id.zip」——同名标题也不互覆。
                # 全部走临时文件，发完即删，不在 outputs/ 里留垃圾。
                ids_param = (q.get("ids") or [""])[0]
                cats_param = (q.get("cats") or [""])[0]
                fmt = (q.get("format") or ["jpg"])[0]
                ids = [s for s in (x.strip() for x in ids_param.split(",")) if s]
                cats = [x.strip() for x in cats_param.split(",")] if cats_param else []
                if not ids:
                    return self._json({"error": "缺少 ids"}, 400)
                if len(ids) > 100:
                    return self._json({"error": "一次最多打包 100 条"}, 400)
                items, missing = [], []
                for i, jid in enumerate(ids):
                    cat = cats[i] if i < len(cats) and cats[i] else "work"
                    if cat == CAT_MINI:
                        zj = _safe_jid(jid)
                        zp = os.path.join(os.path.realpath(str(DSDESIGN.OUT_DIR)),
                                          zj + ".zip") if zj else ""
                        if zp and os.path.isfile(zp):
                            # 名字跟着「歌手-专辑名」走，跟单独下载 ZIP 时看到的一致
                            # （2026-11-01：以前一律叫「迷你CD设计-<jid>」，分不清是哪张专辑）。
                            stem = DSDESIGN.zip_download_name(zj or "")
                            if stem.endswith(".zip"):
                                stem = stem[:-4]
                            items.append((zp, safe_name(stem)))
                        else:
                            missing.append(jid)
                        continue
                    d = jobs_dir_of(jid)
                    m = load_meta(jid) if d else None
                    if not d or not m:
                        missing.append(jid)
                        continue
                    items.append(((d, m.get("title")), safe_name(f"{m.get('title') or '作品'}-{jid}")))
                if not items:
                    return self._json(
                        {"error": "勾选的作品都没有可下载的产出："
                                  + "、".join(missing[:5]) + ("…" if len(missing) > 5 else "")},
                        404)
                with tempfile.TemporaryDirectory() as scratch:
                    combined = os.path.join(scratch, "batch.zip")
                    work_zip = os.path.join(scratch, "work.zip")
                    with zipfile.ZipFile(combined, "w", zipfile.ZIP_DEFLATED) as z:
                        for i, (zp, label) in enumerate(items, 1):
                            if isinstance(zp, tuple):
                                zp = build_zip(*zp, fmt, work_zip)
                            z.write(zp, "%02d %s.zip" % (i, label))
                        if missing:
                            # 部分失败必须让用户看见：下载完的人不会去看服务端日志，
                            # 就在包里放一份说明，写清哪几条没打进来、为什么可能没有。
                            note = ("以下勾选的作品没有打进这个压缩包（目录缺失或已移入回收站）：\n\n"
                                    + "\n".join("- " + x for x in missing)
                                    + "\n\n其余 %d 条为完整 ZIP，解压后每条一个文件夹。" % len(items))
                            z.writestr("说明-有%d条未打包.txt" % len(missing), note)
                    return self._file(
                        combined, name="作品库勾选%d条-%s.zip"
                        % (len(items), time.strftime("%Y%m%d-%H%M%S")))

            return self._json({"error": "bad path"}, 404)
        except BrokenPipeError:
            pass
        except Exception as e:
            try:
                self._json({"error": f"{type(e).__name__}: {e}"}, 500)
            except Exception:
                pass

    # ---------- POST ----------
    def do_POST(self):
        self._sent = False
        u = urlparse(self.path)
        p, q = u.path, parse_qs(u.query)
        if PLAYER.handle(self, p, q, "POST"):
            return
        slog("REQ", "POST %s | UA=%s | REF=%s"
             % (self.path[:110],
                (self.headers.get("User-Agent") or "")[:70],
                (self.headers.get("Referer") or "")[:90]))
        try:
            if DESIGN.handle(self, p, q, "POST"):
                return
            if p == "/api/product-download":
                return self._prepare_product_archive((q.get("name") or ["商品图.zip"])[0])
            if p == "/api/product-export":
                origin = self.headers.get("Origin")
                if origin and origin != "http://" + self.headers.get("Host", ""):
                    self.close_connection = True
                    return self._json({"error": "请在工作台页面内导出商品图"}, 403)
                if (q.get("format") or ["4k"])[0] != "4k":
                    self.close_connection = True
                    return self._json({"error": "商品图导出格式无效"}, 400)
                size = int(self.headers.get("Content-Length") or 0)
                if not 0 < size <= MAX_PRODUCT_BYTES:
                    self.close_connection = True
                    return self._json({"error": "商品图文件大小超出范围"}, 413)
                try:
                    with PRODUCT_ENCODE_LOCK:
                        body = encode_product_jpeg(io.BytesIO(self._body()))
                except ValueError as exc:
                    return self._json({"error": str(exc)}, 400)
                self.send_response(200)
                self.send_header("Content-Type", "image/jpeg")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self._sent = True
                self.wfile.write(body)
                return
            if p == "/api/upload":
                raw = self._body()
                if len(raw) < 100:
                    return self._json({"error": "文件为空"}, 400)
                name = (q.get("name") or ["upload.jpg"])[0]
                ext = os.path.splitext(name)[1].lower() or ".jpg"
                if ext not in (".jpg", ".jpeg", ".png", ".webp", ".bmp", ".svg"):
                    ext = ".jpg"
                uid = uuid.uuid4().hex[:12]
                path = os.path.join(UPLOAD_DIR, uid + ext)
                with open(path, "wb") as f:
                    f.write(raw)
                if ext == ".svg":
                    if b"<svg" not in raw.lower()[:4096]:
                        os.remove(path)
                        return self._json({"error": "不是有效 SVG"}, 400)
                    return self._json({"upload": uid, "name": name, "size": "SVG", "bytes": len(raw)})
                try:
                    im = Image.open(path)
                    w, h = im.size
                except Exception:
                    os.remove(path)
                    return self._json({"error": "不是有效图片"}, 400)
                return self._json({"upload": uid, "name": name,
                                   "size": f"{w}×{h}", "bytes": len(raw)})

            if p == "/api/reveal":
                data = json.loads(self._body() or b"{}")
                jid = data.get("id", "")
                job = JOBS.get(jid)
                d = job["dir"] if job else jobs_dir_of(jid)
                if not d:
                    # 迷你CD 的任务目录不在 outputs/工作台/ 下，单独解析一次
                    d = design_dir_of(jid)
                if not d:
                    return self._json({"error": "job not found"}, 404)
                try:
                    os.startfile(d)  # noqa: S606  (Windows)
                    return self._json({"ok": True})
                except Exception as e:
                    return self._json({"error": str(e)}, 500)

            if p == "/api/jobs/delete":
                # 把作品**移入回收站**（不是删除）：
                #   商品图 → outputs/工作台/_trash/<时间戳>-<id>/
                #   迷你CD → outputs/迷你CD设计/_trash/<时间戳>-<id>/
                # 想找回：把里面的 <id> 目录移回上一级即可。
                # ⚠️ 这里原来是 shutil.rmtree（不可恢复）。改成移走，是因为作品库
                #    现在同时收两类任务，一个「删了就没了」的按钮摆在那儿迟早出事。
                #    原有关卡一个不动：id 形状校验 + realpath 越界校验 + 运行中不许动。
                # 2026-09-19 起同时支持**批量**（作品库能全选了，一条条点太慢）：
                #   {"id":"x","cat":"minicd"}                 → 单条，返回形状与以前一致
                #   {"ids":[{"id":"x","cat":"minicd"}, ...]}  → 批量，逐条报账
                # 批量**不能**只回一句 ok：搬了 8 条成功 7 条，在界面上跟全成功
                # 长得一模一样，剩下那条会永远赖在库里，而用户以为已经删干净了。
                data = json.loads(self._body() or b"{}")
                items = data.get("ids")
                if items is None:
                    # 单条：保持老返回形状（e2e / 脚本还在用）
                    return self._json(*_trash_one(data.get("id"), data.get("cat")))
                if not isinstance(items, list):
                    return self._json({"error": "ids 必须是数组"}, 400)
                if not items:
                    return self._json({"error": "没有要回收的作品"}, 400)
                if len(items) > 500:
                    # 一次点 500 条以上，多半是误操作（比如在全选状态下切错了筛选）
                    return self._json({"error": "一次最多回收 500 条"}, 400)

                moved, failed = [], []
                for it in items:
                    it = it if isinstance(it, dict) else {}
                    jid, cat = it.get("id"), it.get("cat")
                    try:
                        r, code = _trash_one(jid, cat)
                    except Exception as e:
                        # 单条的意外不能把整批打断 —— 记下来继续搬后面的
                        r, code = {"error": "%s: %s" % (type(e).__name__, e)}, 500
                    if code == 200 and isinstance(r, dict) and r.get("ok"):
                        moved.append({"id": jid, "cat": cat or "",
                                      "trashDir": r.get("trashDir")})
                    else:
                        err = (r or {}).get("error") or ("HTTP %s" % code)
                        failed.append({"id": jid, "cat": cat or "", "error": err})
                        slog("WARN", "作品库批量回收失败 %s: %s" % (jid, err))
                if moved:
                    slog("SYS", "作品库批量回收 %d 条（失败 %d 条）" % (len(moved), len(failed)))
                return self._json({"ok": True, "moved": moved, "failed": failed,
                                   "note": "已移入回收站（未删除）"})

            if p == "/api/song/preview":
                import base64 as _b64, io as _io
                req = json.loads(self._body() or b"{}")
                view = str(req.get("view") or "keychain")
                name = str(req.get("name") or "未命名歌曲").strip()
                artist = str(req.get("artist") or "未知歌手").strip()
                pic = str(req.get("pic") or "").strip()
                upload_uid = str(req.get("coverUpload") or "").strip()
                dur_s = 239
                try:
                    raw_dur = str(req.get("dur") or "")
                    if ":" in raw_dur:
                        mm_s, ss_s = raw_dur.split(":", 1)
                        dur_s = max(30, int(mm_s) * 60 + int(ss_s))
                except Exception:
                    pass
                with tempfile.TemporaryDirectory() as td:
                    cpath = os.path.join(td, "cover.jpg")
                    loaded = False
                    if upload_uid:
                        up_p = DSDESIGN._upload_path(upload_uid)
                        if up_p and os.path.isfile(up_p):
                            Image.open(up_p).convert("RGB").save(cpath, "JPEG", quality=92)
                            loaded = True
                    if not loaded and pic:
                        if pic.startswith(("http://", "https://")):
                            im_cov = DSDESIGN._fetch_cover(pic)
                            if im_cov is not None:
                                im_cov.convert("RGB").save(cpath, "JPEG", quality=92)
                                loaded = True
                    if not loaded:
                        return self._json({"error": "封面暂不可用"}, 400)
                    normalize_cover(cpath, 900)
                    ppath = os.path.join(td, "player.png")
                    cmt_raw = str(req.get("comments") or "999+")
                    cmt = "999+" if cmt_raw == "auto" else cmt_raw
                    make_player(
                        cpath, ppath, name, artist, dur_s,
                        width=1000,
                        played_ratio=float(DEFAULTS.get("played", 0.35)),
                        playlist=str(req.get("playlist") or DEFAULTS.get("playlist", "我喜欢的音乐")),
                        likes=str(req.get("likes") or DEFAULTS.get("likes", "999+")),
                        comments=cmt,
                        listeners=str(req.get("listeners") or DEFAULTS.get("listeners", "999+人")),
                        quality=str(DEFAULTS.get("quality", "SQ")),
                        statusbar=False,
                        ratio=float(DEFAULTS.get("ratio", 5.0 / 3.0)),
                        vip=bool(req.get("vip", DEFAULTS.get("vip", True))),
                        follow=bool(req.get("follow", DEFAULTS.get("follow", True))),
                        video_tag=False, fav_loop=True,
                        playback_mode=str(req.get("playbackMode") or "loop"),
                        player_style=resolve_player_style(req.get("playerSkinId")),
                    )
                    def _img_data_url(im_obj, max_side=1440):
                        w, h = im_obj.size
                        if max(w, h) > max_side:
                            r = max_side / float(max(w, h))
                            im_obj = im_obj.resize((max(1, int(w * r)), max(1, int(h * r))), Image.LANCZOS)
                        buf = _io.BytesIO()
                        im_obj.save(buf, format="PNG", optimize=True)
                        return "data:image/png;base64," + _b64.b64encode(buf.getvalue()).decode("ascii")

                    items_out = []
                    if view == "vinyl":
                        vpath = os.path.join(td, "vinyl.png")
                        VINYL.make(
                            cpath, vpath, name, artist, dur_s,
                            width=900,
                            played_ratio=0.10,
                            player_style=resolve_player_style(req.get("playerSkinId")),
                            playback_mode=str(req.get("playbackMode") or "loop"),
                            likes=str(req.get("likes") or "999w+"),
                            comments=cmt,
                            quality=str(DEFAULTS.get("quality", "极高音质")),
                        )
                        with Image.open(vpath) as vim:
                            items_out.append({"label": "黑胶播放界面", "url": _img_data_url(vim.convert("RGBA"), 1440)})
                    else:
                        req_styles = req.get("shopStyles") or ["classic"]
                        if isinstance(req_styles, str):
                            req_styles = [req_styles]
                        styles = [SHOP.parse_style(s) for s in req_styles if s] or ["classic"]
                        bg_mode = "transparent" if (view == "keychain" or req.get("shopBg") == "transparent") else "white"
                        canvas_kind = "square" if view == "keychain" else ((req.get("shopCanvas") or ["square"])[0] if isinstance(req.get("shopCanvas"), list) else "square")
                        for st in styles:
                            ov = shop_assets(st)
                            if ov is None:
                                continue
                            spec = SHOP.style_info(st)
                            im_u = SHOP.build_unit(ppath, ov, kind=canvas_kind, bg=bg_mode, style=st)
                            items_out.append({
                                "style": st,
                                "label": spec.get("label", st),
                                "url": _img_data_url(im_u, 1440),
                            })
                    return self._json({"ok": True, "view": view, "items": items_out})

            if p == "/api/run":
                req = json.loads(self._body() or b"{}")
                mode = req.get("mode", "artist")
                opt = dict(DEFAULTS)
                for k, v in req.items():
                    if k in DEFAULTS or k in ("artist", "song", "pick", "songId",
                                              "songSource", "albummid", "kugouAlbumId", "coverUpload", "selectedSong",
                                              "trackList"):
                        opt[k] = v
                # 类型收敛, 防止前端传字符串把算术搞崩
                for k in ("top", "width", "dpi", "pick", "duration"):
                    try:
                        opt[k] = int(float(opt.get(k) or 0))
                    except Exception:
                        opt[k] = DEFAULTS.get(k, 0)
                try:
                    ratio = float(opt.get("ratio") or DEFAULTS["ratio"])
                    played = float(opt.get("played") or 0.0)
                    # ⚠️ json.loads 接受 Infinity / NaN 字面量，float() 不拦。
                    #    inf 传下去 → 进度条右端算成 inf → 到 PIL 画图那步才炸。
                    if not (math.isfinite(ratio) and math.isfinite(played)):
                        raise ValueError("non-finite")
                    opt["ratio"], opt["played"] = ratio, played
                except Exception:
                    opt["ratio"], opt["played"] = DEFAULTS["ratio"], 0.0
                opt["played"] = max(0.0, min(opt["played"], 1.0))
                # 布尔开关统一走 _as_bool：直接 bool() 会让字符串 "false" 变成 True
                opt["vip"] = _as_bool(opt.get("vip"), True)
                opt["follow"] = _as_bool(opt.get("follow"), True)
                opt["allow_placeholder"] = _as_bool(opt.get("allow_placeholder"), False)
                opt["keychain"] = _as_bool(opt.get("keychain"), False)
                opt["keychainStyles"] = (keychain_styles(opt)
                                          if KC is not None else ["classic"])
                opt["keychainStyle"] = opt["keychainStyles"][0]
                opt["shop"] = _as_bool(opt.get("shop"), False)
                opt["shopGrid"] = _as_bool(opt.get("shopGrid"), True)
                opt["vinyl"] = _as_bool(opt.get("vinyl"), False)
                opt["playerPrint"] = _as_bool(opt.get("playerPrint"), True)
                opt["playerPrintLayout"] = player_print_layout(opt.get("playerPrintLayout"))
                # 宽档位在这里就收敛好，落盘 meta.json 里存的就是干净值
                opt["vinylWidth"] = vinyl_width(opt)
                # 专辑模式（v1.9.0）
                opt["albumCard"] = _as_bool(opt.get("albumCard"), True)
                opt["albumWall"] = _as_bool(opt.get("albumWall"), True)
                opt["albumCardSize"] = album_card_size(opt)
                opt["albumMax"] = album_limit(opt)
                # 画布预设可配置（config/canvas_presets.json），交给 SHOP 收敛，
                # 这里不再写死白名单 —— 否则用户新增的预设会被当非法值丢掉。
                opt["shopCanvas"] = (SHOP.parse_canvases(opt["shopCanvas"])
                                     if SHOP is not None else list(DEFAULTS["shopCanvas"]))
                opt["shopStyles"] = (shop_styles_selected(opt)
                                     if SHOP is not None else ["classic"])
                opt["shopStyle"] = opt["shopStyles"][0]
                opt["shopBg"] = opt.get("shopBg") \
                    if opt.get("shopBg") in ("white", "transparent", "both") else "both"
                opt["top"] = max(1, min(opt["top"] or 10, 50))
                opt["width"] = max(600, min(opt["width"] or 1181, 4000))

                skin_id = opt.get("playerSkinId")
                if mode == "album":
                    skin_id = ""
                if not isinstance(skin_id, str):
                    return self._json({"error": "播放器样式编号无效"}, 400)
                try:
                    resolve_player_style(skin_id)
                except ValueError as exc:
                    return self._json({"error": str(exc)}, 400)
                opt["playerSkinId"] = skin_id

                titles = {"artist": f"{opt.get('artist', '')}",
                          "album": f"{opt.get('artist', '')} · 专辑全集",
                          "song": f"{opt.get('song', '')}"}
                job = new_job(titles.get(mode, "任务"), mode, opt)
                job["shopGrid"] = opt["shopGrid"]   # finish() 收尾时按它决定要不要拼版
                job["playerPrint"] = opt["playerPrint"]
                job["playerPrintLayout"] = opt["playerPrintLayout"]

                runner = {"artist": run_artist, "song": run_song,
                          "album": run_album}.get(mode)
                if not runner:
                    fail(job, f"未知模式：{mode}")
                    return self._json(snap(job))

                def work():
                    try:
                        runner(job, opt)
                    except Exception as e:
                        import traceback
                        fail(job, f"{type(e).__name__}: {e}")
                        log(job, traceback.format_exc()[-900:], "err")

                threading.Thread(target=work, daemon=True).start()
                return self._json(snap(job))

            return self._json({"error": "bad path"}, 404)
        except BrokenPipeError:
            self.close_connection = True
        except Exception as e:
            slog("ERROR", "POST %s -> %s: %s\n%s"
                 % (self.path, type(e).__name__, e, traceback.format_exc()))
            if getattr(self, "_sent", False):
                self.close_connection = True
            else:
                try:
                    self._json({"error": f"{type(e).__name__}: {e}"}, 500)
                except Exception:
                    self.close_connection = True


class Server(ThreadingHTTPServer):
    """默认的 allow_reuse_address=1 在 Windows 上会让**多个进程同时绑定同一个端口**
    （Windows 的 SO_REUSEADDR 语义与 Linux 不同，是「允许抢占」而非「允许复用
    TIME_WAIT」）。结果：旧进程没退干净也能再起一个新进程，两个进程各自持有
    一份内存里的 JOBS 表，请求被随机分发 → 任务查不到、返回内容不一致。
    关掉它，让重复绑定直接失败，由 main() 去做单实例判定。"""
    allow_reuse_address = False
    daemon_threads = True


def probe_instance(port, timeout=1.5):
    """该端口上是否已经有本工作台在运行？是则返回它的 /api/ping 内容。"""
    try:
        with urllib.request.urlopen(
                f"http://127.0.0.1:{port}/api/ping", timeout=timeout) as r:
            d = json.loads(r.read().decode("utf-8"))
            return d if d.get("app") == APP_ID else None
    except Exception:
        return None


def bind_server(prefer, tries=40, force=False):
    """返回 (srv, port, existing)。

    直接 bind，不做「先探测端口再用另一个 socket 绑定」——
    那个写法中间存在竞态窗口，并发启动时两个进程都会认为端口可用。
    """
    for port in range(prefer, prefer + tries):
        existing = probe_instance(port)
        if existing:
            if force:
                slog("SYS", f"端口 {port} 已有实例 pid={existing.get('pid')}，按要求结束它")
                try:
                    os.kill(int(existing["pid"]), 15)
                except Exception as e:
                    slog("WARN", f"结束旧实例失败：{e}")
                for _ in range(20):
                    time.sleep(0.2)
                    if not probe_instance(port, timeout=0.4):
                        break
            else:
                return None, port, existing
        try:
            return Server(("127.0.0.1", port), Handler), port, None
        except OSError:
            continue
    return None, 0, None


def main():
    args = sys.argv[1:]
    # 端口优先级：--port 命令行参数 > 环境变量 MINUET_PORT > 默认 8765
    try:
        prefer = int(os.environ.get("MINUET_PORT") or 8765)
    except ValueError:
        prefer = 8765
    if "--port" in args:
        try:
            prefer = int(args[args.index("--port") + 1])
        except Exception:
            pass
    srv, port, existing = bind_server(prefer, force="--force" in args)
    if not port:
        print(f"找不到可用端口（从 {prefer} 起试了 40 个都被占用了）")
        return
    url = f"http://127.0.0.1:{port}/"
    if existing:
        print("=" * 58)
        print("  工作台已经在运行，直接打开现有窗口即可")
        print("=" * 58)
        print(f"  地址: {url}")
        print(f"  进程: pid={existing.get('pid')}  版本 {existing.get('version')}")
        print("  （想强制重启：  server.py --force）")
        print("=" * 58)
        if "--no-browser" not in args:
            __import__("webbrowser").open(url)
        return
    slog("SYS", f"启动 pid={os.getpid()} port={port} version={VERSION}")
    print("=" * 58)
    print("  网易云商品图工作台")
    print("=" * 58)
    print(f"  地址: {url}")
    print(f"  输出: {OUT_ROOT}")
    print(f"  日志: {LOG_FILE}")
    print(f"  进程: pid={os.getpid()}")
    print("  关闭本窗口即停止服务")
    print("=" * 58)
    if "--no-browser" not in args:
        threading.Timer(0.8, lambda: __import__("webbrowser").open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止")


if __name__ == "__main__":
    main()
