"""Artist biography and paged credits migrated from the local 8011 studio.

Independent of the legacy popular-song source selection. IDs here are always
resolved in NetEase's namespace; returned songs keep their actual performers.
"""
import copy
import hashlib
import json
import re
import threading
import time

import requests

API = 'https://music.163.com/api'
ROLES = {1: '演唱', 2: '作词', 3: '作曲', 4: '编曲', 5: '制作', 6: '演奏'}
HEADERS = {'User-Agent': 'Mozilla/5.0', 'Referer': 'https://music.163.com/'}
_CACHE = {}
_LOCK = threading.Lock()


def _cached(key, fetch):
    with _LOCK:
        hit = _CACHE.get(key)
        if hit and time.monotonic() - hit[0] < 300:
            return copy.deepcopy(hit[1])
    result = fetch()  # Exceptions are deliberately not cached.
    with _LOCK:
        if len(_CACHE) >= 160:
            _CACHE.pop(next(iter(_CACHE)))
        _CACHE[key] = (time.monotonic(), copy.deepcopy(result))
    return result


def _check(body):
    if not isinstance(body, dict) or body.get('code', 200) != 200 or 'verifyType' in body:
        raise RuntimeError('网易云资料接口暂时不可用，请稍后重试')
    return body


def _get(path, params=None):
    response = requests.get(API + path, params=params, headers=HEADERS, timeout=12)
    response.raise_for_status()
    return _check(response.json())


def _norm_artist(s):
    return re.sub(r'[\s·.\-_]+', '', str(s or '').strip().casefold())


def _artist_match_score(artist, target):
    """综合名称匹配度与作品量级给网易云歌手候选打分，避免命中同名低作品路人小号（如 7 首歌的同名“邓紫棋”）。"""
    t = str(target or '').strip().casefold()
    t_norm = _norm_artist(t)
    name = str(artist.get('name') or '').strip().casefold()
    name_norm = _norm_artist(name)
    aliases = [str(v).strip().casefold() for v in (*(artist.get('alias') or []), *(artist.get('transNames') or [])) if str(v).strip()]
    alb = int(artist.get('albumSize') or 0)
    music = int(artist.get('musicSize') or 0)
    mv = int(artist.get('mvSize') or 0)
    popularity = min(alb, 60) * 1.2 + min(music, 200) * 0.15 + min(mv, 50) * 0.4

    name_score = 0.0
    if name == t or (t_norm and name_norm == t_norm):
        name_score = 100.0
    elif len(t) >= 2 and (name.endswith(t) or name.startswith(t + ' ') or name.startswith(t + '(') or name.startswith(t + '（') or (t_norm and name_norm.endswith(t_norm) and len(t_norm) >= 2)):
        # 支持如 "G.E.M.邓紫棋"、"G.E.M. 邓紫棋"、"周杰伦 (Jay)" 等带艺名前缀/括号后缀的官方名
        prefix = name[:-len(t)] if name.endswith(t) else ''
        if not prefix or prefix[-1] in '. ·-_/' or prefix.isascii():
            name_score = 95.0
    elif any(a == t or (t_norm and _norm_artist(a) == t_norm) for a in aliases) and len(aliases) <= 4:
        name_score = 88.0

    if name_score <= 0:
        return -1.0
    return name_score + popularity


def resolve_artist(name):
    name = str(name).strip()[:100]
    if not name:
        raise ValueError('缺少歌手名')

    def fetch():
        body = _get('/search/get', {'s': name, 'type': 100, 'limit': 15, 'offset': 0})
        artists = (body.get('result') or {}).get('artists') or []
        scored = [(_artist_match_score(a, name), a) for a in artists]
        scored = [pair for pair in scored if pair[0] > 0]
        if scored:
            scored.sort(key=lambda pair: pair[0], reverse=True)
            return scored[0][1]
        raise RuntimeError('未找到名称匹配的网易云歌手，现有热门歌曲仍可使用')
    return _cached(('resolve', name.casefold()), fetch)


def song_brief(song):
    artists = song.get('ar') or song.get('artists') or []
    album = song.get('al') or song.get('album') or {}
    seconds = int(song.get('dt') or song.get('duration') or 0) // 1000
    return {'id': song.get('id'), 'name': song.get('name', ''),
            'artist': ' / '.join(a.get('name', '') for a in artists if isinstance(a, dict)),
            'album': album.get('name', ''), 'albumId': album.get('id'),
            'pic': album.get('picUrl', ''), 'dur': f'{seconds // 60:02d}:{seconds % 60:02d}',
            'source': '163'}


def profile(name):
    def fetch():
        resolved = resolve_artist(name)
        body = _get('/v1/artist/' + str(int(resolved['id'])))
        artist = body.get('artist') or {}
        if not artist:
            raise RuntimeError('未取到歌手资料，请重试')
        return {'artist': {'id': artist.get('id') or resolved['id'], 'name': artist.get('name', name),
            'aliases': artist.get('alias') or resolved.get('alias') or [],
            'brief': (artist.get('briefDesc') or '').strip(),
            'pic': artist.get('picUrl') or artist.get('img1v1Url') or '',
            'musicSize': artist.get('musicSize') or 0, 'albumSize': artist.get('albumSize') or 0,
            'mvSize': artist.get('mvSize') or 0}, 'source': '163'}
    return _cached(('profile', str(name).casefold()), fetch)


def _eapi(path, payload):
    # Same client protocol as 8011; AES is imported lazily so other studio
    # functions continue working even before the optional dependency is installed.
    from Crypto.Cipher import AES
    key = b'e82ckenh8dichen8'
    text = json.dumps(payload, separators=(',', ':'))
    digest = hashlib.md5(f'nobody{path}use{text}md5forencrypt'.encode()).hexdigest()
    raw = f'{path}-36cd479b6b5-{text}-36cd479b6b5-{digest}'.encode()
    n = 16 - len(raw) % 16
    encrypted = AES.new(key, AES.MODE_ECB).encrypt(raw + bytes([n]) * n).hex().upper()
    headers = dict(HEADERS, Cookie='os=pc; appver=3.1.19.204510;')
    response = requests.post('https://interface.music.163.com/eapi' + path,
        data={'params': encrypted}, headers=headers, timeout=15)
    response.raise_for_status()
    try:
        body = response.json()
    except ValueError:
        plain = AES.new(key, AES.MODE_ECB).decrypt(response.content)
        body, _ = json.JSONDecoder().raw_decode(plain.decode('utf-8', 'ignore'))
    return _check(body)


def works(artist_id, work_type=1, limit=50, offset=0):
    artist_id, work_type, limit, offset = map(int, (artist_id, work_type, limit, offset))
    if artist_id <= 0 or work_type not in ROLES or not 1 <= limit <= 100 or not 0 <= offset <= 100000:
        raise ValueError('歌手、作品分类或分页参数无效')

    def fetch():
        body = _check(_eapi('/api/v1/artist/songs', {
            'header': {'os': 'pc', 'appver': '3.1.19.204510', 'requestId': 0}, 'e_r': True,
            'id': str(artist_id), 'private_cloud': 'true', 'work_type': work_type,
            'order': 'hot', 'offset': offset, 'limit': limit}))
        if not isinstance(body.get('songs'), list):
            raise RuntimeError('作品接口没有返回有效列表，请重试')
        songs = [song_brief(s) for s in body['songs']]
        total = int(body.get('total') or len(songs))
        return {'songs': songs, 'total': total, 'more': bool(body.get('more', offset + len(songs) < total)),
                'offset': offset, 'limit': limit, 'role': ROLES[work_type], 'source': '163'}
    return _cached(('works', artist_id, work_type, limit, offset), fetch)
