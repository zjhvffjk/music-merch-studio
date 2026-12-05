"""Player API and trusted, user-imported LX scripts. No bundled music sources.

Data lives outside the checkout by default. vm limits are defense in depth;
Node's vm is not a security boundary for deliberately hostile scripts.
"""
import hashlib
import hmac
import http.client
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import ssl
import subprocess
import tempfile
import threading
import time
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit
import urllib.request

HERE = Path(__file__).resolve().parent
ALIASES = {'netease': 'wy', 'qq': 'tx', 'kugou': 'kg', 'kuwo': 'kw', 'migu': 'mg'}
UNRESOLVED = {'ok': False, 'code': 'NO_SOURCE_OR_UNRESOLVED', 'error':
              '当前未配置可用音源或未解析到可播地址，可导入本地音频或在右上角「音源」导入 LX 脚本。'}
EMPTY_LYRICS = {'ok': True, 'lrc': '', 'tlyric': '', 'provider': ''}
MAX_CODE = 1024 * 1024


FAKE_IP_V4 = ipaddress.ip_network('198.18.0.0/15')
FAKE_IP_V6 = ipaddress.ip_network('2001:2::/48')


class UpstreamError(RuntimeError):
    """上游音频或元数据服务返回非预期状态时抛出，由 HTTP 层映射为 502。"""


def public_target(url):
    """Resolve once; reject mixed public/private DNS answers and special ranges.

    Allow RFC 2544 (198.18.0.0/15) and RFC 5180 (2001:2::/48) only when resolved
    from a real domain name (Clash/Mihomo TUN Fake-IP), never as IP literals.
    """
    parsed = urlsplit(url)
    if (parsed.scheme not in ('http', 'https') or not parsed.hostname or
            parsed.username is not None or parsed.password is not None or
            any(ord(c) < 33 for c in url)):
        raise ValueError('音频地址必须为合法 HTTP/HTTPS 地址')
    host = parsed.hostname.lower().rstrip('.')
    host_is_ip = False
    try:
        ipaddress.ip_address(host)
        host_is_ip = True
    except ValueError:
        host_is_ip = False
    reserved_suffixes = ('.local', '.localhost', '.internal', '.lan', '.home', '.arpa', '.localdomain', '.corp')
    if not host_is_ip and (host == 'localhost' or host.endswith(reserved_suffixes)):
        raise ValueError('禁止访问内网、环回或保留地址')
    port = parsed.port or (443 if parsed.scheme == 'https' else 80)
    addresses = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    if not addresses:
        raise ValueError('无法解析目标地址')
    for entry in addresses:
        ip = ipaddress.ip_address(entry[4][0])
        if not host_is_ip and '.' in host:
            if (ip.version == 4 and ip in FAKE_IP_V4) or (ip.version == 6 and ip in FAKE_IP_V6):
                continue
        if (not ip.is_global or ip.is_multicast or ip.is_reserved or
                (ip.version == 6 and (ip.ipv4_mapped or ip.sixtofour or ip.teredo))):
            raise ValueError('禁止访问内网、环回或保留地址')
    return parsed, addresses[0]


def safe_headers(headers):
    allowed = {'user-agent', 'referer', 'origin', 'accept', 'authorization', 'cookie'}
    if not isinstance(headers, dict):
        return {}
    return {str(k): str(v) for k, v in headers.items()
            if str(k).lower() in allowed and len(str(v)) < 8192
            and not any(ord(c) < 32 or ord(c) == 127 for c in str(v))}


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """每次跟随 HTTP 重定向前强制重新校验目标是否为公网，并剥离敏感头，最多 5 跳。"""
    max_redirections = 5

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = urljoin(req.full_url, newurl)
        public_target(target)
        new_req = super().redirect_request(req, fp, code, msg, headers, target)
        if new_req is not None:
            kept = {k: v for k, v in req.header_items() if k.lower() in ('range', 'accept', 'user-agent')}
            new_req.headers = kept
            new_req.unredirected_hdrs = {}
        return new_req


_SAFE_PROXY_OPENER = urllib.request.build_opener(_SafeRedirectHandler())


def open_public_via_proxy(url, headers=None, timeout=10):
    """For builtin trusted public music endpoints: validates every hop with public_target,
    then uses system proxy routing (e.g. Clash DIRECT for domestic CDNs) so Bilibili
    does not reject egress with HTTP 412."""
    public_target(url)
    req = urllib.request.Request(url, headers=dict(headers or {}))
    try:
        resp = _SAFE_PROXY_OPENER.open(req, timeout=timeout)
    except urllib.error.HTTPError as exc:
        resp = exc
    return resp


class NetworkResponse:
    def __init__(self, connection, response):
        self.connection, self.response = connection, response
        self.status, self.headers = response.status, response.headers

    def read(self, size=-1):
        return self.response.read(size)

    def close(self):
        self.response.close()
        self.connection.close()


def open_public(url, headers=None, timeout=5):
    """No environment proxy; pinned address, TLS hostname validation, safe redirects."""
    deadline = time.monotonic() + timeout
    headers = dict(headers or {})
    for _ in range(5):
        parsed, address = public_target(url)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError('网络请求超时')
        family, socktype, proto, _, sockaddr = address
        conn_cls = http.client.HTTPSConnection if parsed.scheme == 'https' else http.client.HTTPConnection
        default_port = 443 if parsed.scheme == 'https' else 80
        connection = conn_cls(parsed.hostname, parsed.port or default_port, timeout=remaining)
        sock = None
        try:
            sock = socket.socket(family, socktype, proto)
            sock.settimeout(remaining)
            sock.connect(sockaddr)
            if parsed.scheme == 'https':
                sock = ssl.create_default_context().wrap_socket(sock, server_hostname=parsed.hostname)
            connection.sock = sock
            path = parsed.path or '/'
            if parsed.query:
                path += '?' + parsed.query
            connection.request('GET', path, headers=headers)
            response = connection.getresponse()
            if response.status in (301, 302, 303, 307, 308) and response.getheader('Location'):
                url = urljoin(url, response.getheader('Location'))
                response.close()
                connection.close()
                headers = {k: v for k, v in headers.items() if k.lower() in ('range', 'accept')}
                continue
            sock.settimeout(max(timeout, 10))
            return NetworkResponse(connection, response)
        except Exception:
            if sock is not None:
                sock.close()
            connection.close()
            raise
    raise ValueError('重定向次数过多')


class PlayerService:
    def __init__(self, data_dir=None, *, opener=None, validator=None, token_ttl=1800, enable_builtin_fallback=False):
        # Injection is only a Python testing seam; never configurable by HTTP.
        workspace = hashlib.sha256(str(HERE.parent).encode()).hexdigest()[:12]
        self.data_dir = Path(data_dir) if data_dir else Path.home() / '.local' / 'share' / 'musicmerch-player' / workspace
        self.opener = opener or open_public
        self.validator = validator or public_target
        self.token_ttl = token_ttl
        self.enable_builtin_fallback = bool(enable_builtin_fallback)
        self.lock = threading.RLock()
        self.host_slots = threading.BoundedSemaphore(4)
        self._bili_cookie = ''
        self._bili_cookie_exp = 0.0
        self._resolve_cache = {}
        self.tokens = {}
        self.secret = secrets.token_bytes(32)

    def _load(self):
        path = self.data_dir / 'sources.json'
        return json.loads(path.read_text('utf-8')) if path.exists() else []

    def _save(self, sources):
        self.data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd, name = tempfile.mkstemp(dir=self.data_dir, suffix='.json')
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as file:
                json.dump(sources, file, ensure_ascii=False)
            os.replace(name, self.data_dir / 'sources.json')
        finally:
            if os.path.exists(name):
                os.unlink(name)

    def _script(self, source_id):
        if not isinstance(source_id, str) or not re.fullmatch(r'[0-9a-f]{32}', source_id):
            raise ValueError('音源 ID 无效')
        return self.data_dir / 'scripts' / (source_id + '.js')

    def host(self, command, path, payload=None):
        node = shutil.which('node')
        if not node:
            return {'ok': False, 'error': '未安装 Node.js，无法运行 LX 脚本'}
        env = {k: os.environ[k] for k in ('PATH', 'SYSTEMROOT', 'WINDIR', 'TEMP', 'TMP') if k in os.environ}
        args = [node, '--max-old-space-size=64', str(HERE / 'lx_host.mjs'), command, str(path)]
        if payload is not None:
            args.append(json.dumps(payload, ensure_ascii=False))
        if not self.host_slots.acquire(timeout=1):
            return {'ok': False, 'error': '音源请求繁忙，请稍后重试'}
        try:
            result = subprocess.run(args, cwd=HERE, env=env, capture_output=True, text=True,
                                    encoding='utf-8', timeout=9 if command == 'inspect' else 16)
            parsed = json.loads(result.stdout)
            return parsed if isinstance(parsed, dict) else {'ok': False, 'error': 'LX 输出格式无效'}
        except subprocess.TimeoutExpired:
            return {'ok': False, 'error': 'LX 脚本执行超时'}
        except (OSError, ValueError):
            return {'ok': False, 'error': 'LX 脚本执行失败或输出无效'}
        finally:
            self.host_slots.release()

    def sources(self):
        with self.lock:
            return {'ok': True, 'sources': self._load()}

    def import_source(self, body):
        code = body.get('code')
        if not isinstance(code, str) or not code.strip():
            raise ValueError('请输入非空 LX JavaScript 脚本')
        if len(code.encode('utf-8')) > MAX_CODE:
            raise ValueError('LX 脚本不能超过 1 MiB')
        source_id = secrets.token_hex(16)
        path = self._script(source_id)
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        path.write_text(code, encoding='utf-8')
        try:
            result = self.host('inspect', path)
            if not result.get('ok'):
                raise ValueError(result.get('error') or 'LX 脚本语法或协议错误')
            source = {'id': source_id, 'name': str(body.get('name') or result.get('name') or body.get('filename') or 'LX 自定义源')[:200],
                      'version': result.get('version', ''), 'description': result.get('description', ''),
                      'enabled': True, 'status': 'ok', 'error': '', 'platforms': result['sources'],
                      'updatedAt': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}
            with self.lock:
                sources = self._load()
                sources.append(source)
                self._save(sources)
            return {'ok': True, 'source': source}
        except Exception:
            path.unlink(missing_ok=True)
            raise

    def import_source_url(self, body):
        """从安全公网 URL 下载 LX .js 脚本并走完整沙箱校验导入。"""
        raw_url = str(body.get('url') or '').strip()
        if not raw_url:
            raise ValueError('请输入 LX 脚本链接')
        self.validator(raw_url)
        opener = open_public_via_proxy if self.opener is open_public else self.opener
        resp = opener(raw_url, headers={'User-Agent': 'Mozilla/5.0'}, timeout=10)
        try:
            if resp.status != 200:
                raise ValueError(f'无法下载脚本（HTTP {resp.status}）')
            raw = resp.read(MAX_CODE + 1)
            if len(raw) > MAX_CODE:
                raise ValueError('LX 脚本不能超过 1 MiB')
            code = raw.decode('utf-8')
        finally:
            resp.close()
        filename = urlsplit(raw_url).path.rsplit('/', 1)[-1] or 'remote-lx-source.js'
        return self.import_source({'code': code, 'filename': filename, 'name': body.get('name') or ''})

    def import_link(self, body):
        """解析网易云歌单链接或 Bilibili 视频/多 P 合集链接，返回标准化歌单与曲目列表。"""
        raw = str(body.get('url') or '').strip()
        if not raw:
            raise ValueError('请粘贴网易云歌单链接或 B 站视频/合集链接')

        # 1. 网易云歌单链接（支持 music.163.com/#/playlist?id=xxx 或 playlist?id=xxx）
        m_ne = re.search(r'(?:music\.163\.com[^\s]*playlist[^\d]*|[?&]id=)(\d{4,})', raw) if '163.com' in raw else None
        if m_ne:
            pid = m_ne.group(1)
            headers = {'User-Agent': 'Mozilla/5.0', 'Referer': 'https://music.163.com/'}
            data = self._open_json(
                'https://music.163.com/api/v6/playlist/detail?' + urlencode({'id': pid, 'n': 100}),
                headers,
                timeout=8,
            )
            pl = (data or {}).get('playlist') or {}
            tracks_raw = pl.get('tracks') or []
            if not tracks_raw:
                raise ValueError('未解析到网易云歌单曲目，请确认歌单为公开状态')
            tracks = []
            for s in tracks_raw[:100]:
                if not isinstance(s, dict) or not s.get('name'):
                    continue
                ar = ' / '.join(str(a.get('name') or '') for a in (s.get('ar') or []) if isinstance(a, dict) and a.get('name'))
                al = s.get('al') or {}
                sid = str(s.get('id') or '')
                tracks.append({
                    'key': f'163::{sid or s["name"]}',
                    'title': str(s['name']),
                    'artist': ar,
                    'album': str(al.get('name') or ''),
                    'cover': str(al.get('picUrl') or ''),
                    'songId': sid,
                    'source': '163',
                })
            return {
                'ok': True,
                'provider': 'netease-playlist',
                'name': str(pl.get('name') or f'网易云歌单 {pid}')[:60],
                'tracks': tracks,
            }

        # 2. Bilibili 视频 / 多 P 合集链接（提取 BV 号）
        m_bv = re.search(r'(BV[0-9A-Za-z]{10})', raw)
        if m_bv:
            bvid = m_bv.group(1)
            headers = self._bili_headers()
            info = self._open_json('https://api.bilibili.com/x/web-interface/view?' + urlencode({'bvid': bvid}), headers, timeout=8)
            vd = (info or {}).get('data') or {}
            if not vd:
                raise ValueError('未解析到 B 站视频信息')
            owner = str((vd.get('owner') or {}).get('name') or 'Bilibili')
            cover = str(vd.get('pic') or '')
            if cover.startswith('http://'):
                cover = 'https://' + cover[7:]
            main_title = str(vd.get('title') or bvid).strip()
            pages = vd.get('pages') or []
            tracks = []
            if len(pages) > 1:
                for p in pages[:80]:
                    part = str(p.get('part') or f'P{p.get("page", 1)}').strip()
                    tracks.append({
                        'key': f'bili::{bvid}::p{p.get("page", 1)}',
                        'title': part,
                        'artist': owner,
                        'album': main_title,
                        'cover': cover,
                        'songId': f'{bvid}_p{p.get("page", 1)}',
                        'source': 'bilibili',
                    })
            else:
                tracks.append({
                    'key': f'bili::{bvid}',
                    'title': main_title,
                    'artist': owner,
                    'album': 'Bilibili',
                    'cover': cover,
                    'songId': bvid,
                    'source': 'bilibili',
                })
            return {
                'ok': True,
                'provider': 'bilibili',
                'name': main_title[:60],
                'tracks': tracks,
            }

        raise ValueError('暂仅支持网易云歌单链接（music.163.com）或 B 站视频/合集链接（含 BV 号）')

    def toggle(self, body):
        if not isinstance(body.get('enabled'), bool):
            raise ValueError('enabled 必须为布尔值')
        with self.lock:
            sources = self._load()
            for source in sources:
                if source['id'] == body.get('id'):
                    source['enabled'] = body['enabled']
                    source['updatedAt'] = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())
                    self._save(sources)
                    return {'ok': True, 'source': source}
        raise ValueError('未找到音源')

    def delete(self, source_id):
        path = self._script(source_id)
        with self.lock:
            sources = self._load()
            self._save([s for s in sources if s['id'] != source_id])
            path.unlink(missing_ok=True)
            self.tokens = {k: v for k, v in self.tokens.items() if v['sourceId'] != source_id}
        return {'ok': True}

    def _token(self, url, headers, source_id, content_type=''):
        nonce = secrets.token_urlsafe(24)
        token = nonce + '.' + hmac.new(self.secret, nonce.encode(), hashlib.sha256).hexdigest()
        with self.lock:
            now = time.monotonic()
            self.tokens = {k: v for k, v in self.tokens.items() if v['expires'] > now}
            if len(self.tokens) >= 2048:
                del self.tokens[next(iter(self.tokens))]
            self.tokens[token] = {'url': url, 'headers': safe_headers(headers), 'sourceId': source_id,
                                  'contentType': str(content_type or ''),
                                  'expires': now + self.token_ttl}
        return token

    def _open_json(self, url, headers, timeout=6):
        opener = open_public_via_proxy if self.opener is open_public else self.opener
        response = opener(url, headers=headers, timeout=timeout)
        try:
            if response.status != 200:
                return None
            return json.loads(response.read(2 * 1024 * 1024))
        finally:
            response.close()

    def _bili_headers(self):
        ua = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36'
        headers = {'User-Agent': ua, 'Referer': 'https://www.bilibili.com/', 'Origin': 'https://www.bilibili.com'}
        now = time.monotonic()
        with self.lock:
            cached = self._bili_cookie if self._bili_cookie_exp > now else ''
        if not cached:
            try:
                spi = self._open_json('https://api.bilibili.com/x/frontend/finger/spi', headers, timeout=5)
                b3 = ((spi or {}).get('data') or {}).get('b_3', '')
                if b3:
                    cached = 'buvid3=' + str(b3)
                    with self.lock:
                        self._bili_cookie = cached
                        self._bili_cookie_exp = now + 600
            except Exception:
                cached = ''
        if cached:
            headers['Cookie'] = cached
        return headers

    @staticmethod
    def _parse_bili_duration(raw):
        parts = [int(p) for p in re.findall(r'\d+', str(raw or ''))]
        if len(parts) == 2:
            return parts[0] * 60 + parts[1]
        if len(parts) == 3:
            return parts[0] * 3600 + parts[1] * 60 + parts[2]
        return 0

    @staticmethod
    def _norm_key(title, artist):
        return (
            re.sub(r'\s+', ' ', str(title or '').strip().lower()),
            re.sub(r'\s+', ' ', str(artist or '').strip().lower()),
        )

    @classmethod
    def _score_bili_candidate(cls, item, title, artist):
        """对 Bilibili 搜索候选打分：优先原版/官方完整音轨，压低翻唱、Live、伴奏、变速等。"""
        raw_t = re.sub(r'<[^>]+>', '', str(item.get('title') or '')).lower()
        title_l = str(title or '').strip().lower()
        artist_l = str(artist or '').strip().lower()
        # 提取去除括号修饰后的核心歌名（如 "晴天 (Live)" -> "晴天"）
        clean_title = re.sub(r'[\(\（\[【].*?[\)\）\]】]', '', title_l).strip() or title_l
        dur = cls._parse_bili_duration(item.get('duration'))
        s = 0
        if 90 <= dur <= 600:
            s += 55
        elif 45 <= dur < 90 or 600 < dur <= 900:
            s += 20
        elif dur > 1200 or (0 < dur < 30):
            s -= 40

        if title_l and title_l in raw_t:
            s += 35
        elif clean_title and clean_title in raw_t:
            s += 24
        if artist_l and artist_l in raw_t:
            s += 25
        else:
            # 多歌手（如 "温岚 / 周杰伦"）按词命中加分
            artist_parts = [p.strip() for p in re.split(r'[/、,&，]', artist_l) if p.strip()]
            if artist_parts and any(p in raw_t for p in artist_parts):
                s += 16

        if any(k in raw_t for k in ('原版', '原声', '官方', 'official', 'mv', '无损', 'hi-res', 'flac', '高音质', '完整版', '录音室', '歌词')):
            s += 14

        # 若原曲标题本身不含下列关键词，则对翻唱/现场/伴奏/变速/合集降权
        penalties = [
            ('翻唱', 42), ('cover', 38), ('伴奏', 48), ('消音', 45), ('卡拉ok', 45), ('ktv', 40),
            ('纯音乐', 36), ('钢琴版', 36), ('吉他版', 36), ('吉他弹唱', 40), ('教学', 45),
            ('反应', 45), ('reaction', 45), ('鬼畜', 50), ('串烧', 45), ('合集', 42), ('混剪', 38),
            ('变速', 38), ('降调', 38), ('0.8x', 38), ('1.2x', 38), ('dj', 32), ('remix', 26),
            ('live', 24), ('现场', 24), ('演唱会', 26), ('饭拍', 35),
        ]
        for kw, pen in penalties:
            if kw in raw_t and kw not in title_l:
                s -= pen

        return (s, int(item.get('play') or 0))

    def _resolve_bilibili_public(self, title, artist):
        keyword = ' '.join(x for x in (str(artist or '').strip(), str(title or '').strip()) if x).strip()
        if not keyword:
            return None
        cache_key = self._norm_key(title, artist)
        now = time.monotonic()
        with self.lock:
            hit = self._resolve_cache.get(cache_key)
            if hit and hit['expires'] > now:
                token = self._token(hit['url'], hit['headers'], 'builtin-bilibili', content_type=hit['contentType'])
                return {
                    'ok': True,
                    'url': hit['url'],
                    'streamUrl': '/api/player/stream?token=' + token,
                    'quality': hit['quality'],
                    'provider': hit['provider'],
                    'sourceId': 'builtin-bilibili',
                    'bvid': hit['bvid'],
                    'cached': True,
                }
            if hit:
                self._resolve_cache.pop(cache_key, None)

        headers = self._bili_headers()
        search_url = 'https://api.bilibili.com/x/web-interface/search/type?' + urlencode({
            'search_type': 'video', 'keyword': keyword, 'page': 1, 'page_size': 10,
        })
        sr = self._open_json(search_url, headers, timeout=6)
        items = ((sr or {}).get('data') or {}).get('result') or []
        if not items:
            return None

        ranked = sorted(
            [it for it in items if it.get('bvid')],
            key=lambda it: self._score_bili_candidate(it, title, artist),
            reverse=True,
        )
        for cand in ranked[:3]:
            bvid = str(cand['bvid'])
            try:
                pl = self._open_json('https://api.bilibili.com/x/player/pagelist?' + urlencode({'bvid': bvid}), headers, timeout=5)
                pages = (pl or {}).get('data') or []
                if not pages or not pages[0].get('cid'):
                    continue
                cid = pages[0]['cid']
                pu = self._open_json(
                    'https://api.bilibili.com/x/player/playurl?' + urlencode({'bvid': bvid, 'cid': cid, 'fnval': 16, 'fourk': 0}),
                    headers,
                    timeout=6,
                )
                audios = (((pu or {}).get('data') or {}).get('dash') or {}).get('audio') or []
                if not audios:
                    continue
                best = sorted(audios, key=lambda x: int(x.get('bandwidth') or 0), reverse=True)[0]
                aurl = best.get('baseUrl') or best.get('base_url') or ''
                if not aurl:
                    continue
                self.validator(aurl)
                mime = str(best.get('mimeType') or best.get('mime_type') or 'audio/mp4')
                stream_headers = {'User-Agent': headers['User-Agent'], 'Referer': 'https://www.bilibili.com/'}
                with self.lock:
                    if len(self._resolve_cache) >= 256:
                        oldest = min(self._resolve_cache.items(), key=lambda kv: kv[1]['expires'])[0]
                        self._resolve_cache.pop(oldest, None)
                    self._resolve_cache[cache_key] = {
                        'url': aurl,
                        'headers': stream_headers,
                        'contentType': mime,
                        'quality': 'HQ',
                        'provider': 'Bilibili 公开音轨',
                        'bvid': bvid,
                        'expires': time.monotonic() + 600,
                    }
                token = self._token(aurl, stream_headers, 'builtin-bilibili', content_type=mime)
                return {
                    'ok': True,
                    'url': aurl,
                    'streamUrl': '/api/player/stream?token=' + token,
                    'quality': 'HQ',
                    'provider': 'Bilibili 公开音轨',
                    'sourceId': 'builtin-bilibili',
                    'bvid': bvid,
                }
            except Exception:
                continue
        return None

    def resolve(self, body):
        platform = ALIASES.get(body.get('source'), body.get('source'))
        for source in self.sources()['sources']:
            if not source['enabled'] or source['status'] != 'ok':
                continue
            platforms = sorted(source['platforms'], key=lambda p: p['id'] != platform)
            for p in platforms:
                if 'actions' in p and 'musicUrl' not in p['actions']:
                    continue
                quality = body.get('quality') or '128k'
                qualities = p.get('qualitys') or p.get('qualities') or []
                if qualities and quality not in qualities:
                    quality = qualities[0]
                song_id = body.get('songId') or ''
                payload = {'source': p['id'], 'action': 'musicUrl', 'info': {'type': quality, 'musicInfo': {
                    'name': body.get('title', ''), 'singer': body.get('artist', ''), 'albumName': body.get('album', ''),
                    'songmid': song_id, 'hash': song_id, 'id': song_id, 'interval': body.get('interval', '')}}}
                result = self.host('resolve', self._script(source['id']), payload)
                if not result.get('ok'):
                    continue
                try:
                    self.validator(result['url'])
                except (ValueError, OSError, KeyError):
                    continue
                token = self._token(result['url'], result.get('headers'), source['id'])
                return {'ok': True, 'url': result['url'], 'streamUrl': '/api/player/stream?token=' + token,
                        'quality': result.get('quality') or quality, 'provider': p.get('name') or p['id'], 'sourceId': source['id']}
        if self.enable_builtin_fallback and (body.get('title') or '').strip():
            try:
                bili = self._resolve_bilibili_public(body.get('title', ''), body.get('artist', ''))
                if bili:
                    return bili
            except Exception:
                pass
        return dict(UNRESOLVED)

    def stream(self, token, range_header=None):
        with self.lock:
            entry = self.tokens.get(token)
            if not entry or entry['expires'] <= time.monotonic():
                self.tokens.pop(token, None)
                raise ValueError('播放令牌无效或已过期，请重新播放')
            entry = dict(entry)
        headers = dict(entry['headers'])
        if range_header:
            if not re.fullmatch(r'bytes=(?:\d+-\d*|-\d+)', range_header):
                raise ValueError('Range 请求格式无效')
            headers['Range'] = range_header
        # Recheck DNS at use time. open_public also pins the checked address.
        self.validator(entry['url'])
        opener = open_public_via_proxy if (entry.get('sourceId') == 'builtin-bilibili' and self.opener is open_public) else self.opener
        resp = opener(entry['url'], headers=headers, timeout=10)
        if entry.get('contentType'):
            resp.fallback_content_type = entry['contentType']
        return resp

    def _search_netease_song_id(self, title, artist, timeout):
        """当非网易云曲目（如 QQ 来源）缺少网易云 ID 时，按歌名+歌手匹配网易云曲目 ID 以获取中文同步歌词。"""
        kw = ' '.join(x for x in (str(title or '').strip(), str(artist or '').strip()) if x).strip()
        if not kw or timeout <= 0.3:
            return ''
        opener = open_public_via_proxy if self.opener is open_public else self.opener
        url = 'https://music.163.com/api/search/get/web?' + urlencode({'s': kw, 'type': 1, 'limit': 5, 'offset': 0})
        headers = {'User-Agent': 'Mozilla/5.0', 'Referer': 'https://music.163.com/'}
        response = None
        try:
            response = opener(url, headers=headers, timeout=min(timeout, 2.5))
            if response.status != 200:
                return ''
            data = json.loads(response.read(512 * 1024))
            songs = ((data.get('result') or {}).get('songs')) or []
            if not songs:
                return ''
            title_l = str(title or '').strip().lower()
            artist_l = str(artist or '').strip().lower()
            artist_parts = [p.strip() for p in re.split(r'[/、,&，]', artist_l) if p.strip()]

            def match_score(song):
                sname = str(song.get('name') or '').lower()
                sartists = ' '.join(str(a.get('name') or '').lower() for a in (song.get('artists') or []))
                sc = 0
                if title_l and sname == title_l:
                    sc += 40
                elif title_l and title_l in sname:
                    sc += 25
                if artist_l and artist_l in sartists:
                    sc += 30
                elif artist_parts and any(p in sartists for p in artist_parts):
                    sc += 20
                return sc

            best = max(songs, key=match_score)
            sid = str(best.get('id') or '')
            return sid if re.fullmatch(r'[0-9]+', sid) else ''
        except Exception:
            return ''
        finally:
            if response:
                response.close()

    def lyrics(self, query):
        deadline = time.monotonic() + 5
        opener = open_public_via_proxy if self.opener is open_public else self.opener
        candidates = []
        song_id = str(query.get('songId', '') or '').strip()
        source = str(query.get('source', '') or '').strip().lower()
        title = str(query.get('title', '') or '').strip()
        artist = str(query.get('artist', '') or '').strip()

        if source in ('netease', 'wy', '163') and re.fullmatch(r'[0-9]+', song_id):
            candidates.append(('netease', 'https://music.163.com/api/song/lyric?' + urlencode({'id': song_id, 'lv': -1, 'tv': -1})))
        elif title:
            found_id = self._search_netease_song_id(title, artist, deadline - time.monotonic())
            if found_id:
                candidates.append(('netease', 'https://music.163.com/api/song/lyric?' + urlencode({'id': found_id, 'lv': -1, 'tv': -1})))

        if title:
            candidates.append(('lrclib', 'https://lrclib.net/api/get?' + urlencode({'track_name': title, 'artist_name': artist})))

        for provider, url in candidates:
            response = None
            try:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                headers = {'User-Agent': 'Mozilla/5.0', 'Referer': 'https://music.163.com/'} if provider == 'netease' else {'User-Agent': 'Mozilla/5.0'}
                response = opener(url, headers=headers, timeout=remaining)
                if response.status != 200:
                    continue
                data = json.loads(response.read(1024 * 1024))
                lrc = (data.get('lrc') or {}).get('lyric', '') if provider == 'netease' else data.get('syncedLyrics', '')
                tlyric = (data.get('tlyric') or {}).get('lyric', '') if provider == 'netease' else ''
                if isinstance(lrc, str) and lrc:
                    return {'ok': True, 'lrc': lrc, 'tlyric': tlyric if isinstance(tlyric, str) else '', 'provider': provider}
            except Exception:
                pass
            finally:
                if response:
                    response.close()
        return dict(EMPTY_LYRICS)


SERVICE = PlayerService(enable_builtin_fallback=True)


def handle(handler, path, query, method):
    """Return True only for the isolated /api/player/ namespace."""
    if not path.startswith('/api/player/'):
        return False
    try:
        if method == 'OPTIONS':
            handler.send_response(204)
            handler.send_header('Access-Control-Allow-Origin', '*')
            handler.send_header('Access-Control-Allow-Methods', 'GET, POST, DELETE, OPTIONS')
            handler.send_header('Access-Control-Allow-Headers', 'Content-Type, Range')
            handler.send_header('Content-Length', '0')
            handler.end_headers()
            handler._sent = True
            return True
        body = {}
        if method in ('POST', 'DELETE'):
            origin = handler.headers.get('Origin')
            host_hdr = handler.headers.get('Host', '')
            if origin and origin not in ('http://' + host_hdr, 'https://' + host_hdr):
                handler.close_connection = True
                handler._json({'ok': False, 'error': '请在工作台页面中管理音源'}, 403)
                return True
        if method == 'POST':
            size = int(handler.headers.get('Content-Length') or 0)
            if not 0 < size <= MAX_CODE * 6 + 4096:
                handler.close_connection = True
                raise ValueError('请求为空或超过大小限制')
            body = json.loads(handler.rfile.read(size))
            if not isinstance(body, dict):
                raise ValueError('请求必须为 JSON 对象')
        if method == 'GET' and path == '/api/player/sources':
            result = SERVICE.sources()
        elif method == 'POST' and path == '/api/player/sources/import':
            result = SERVICE.import_source(body)
        elif method == 'POST' and path == '/api/player/sources/import-url':
            result = SERVICE.import_source_url(body)
        elif method == 'POST' and path == '/api/player/import-link':
            result = SERVICE.import_link(body)
        elif method == 'POST' and path == '/api/player/sources/toggle':
            result = SERVICE.toggle(body)
        elif method == 'POST' and path == '/api/player/sources/delete':
            result = SERVICE.delete(body.get('id'))
        elif method == 'DELETE' and path.startswith('/api/player/sources/'):
            result = SERVICE.delete(path.rsplit('/', 1)[1])
        elif method == 'POST' and path == '/api/player/resolve':
            result = SERVICE.resolve(body)
        elif method == 'GET' and path == '/api/player/lyrics':
            result = SERVICE.lyrics({k: v[0] for k, v in query.items()})
        elif method == 'GET' and path == '/api/player/stream':
            response = SERVICE.stream((query.get('token') or [''])[0], handler.headers.get('Range'))
            try:
                if response.status not in (200, 206, 416):
                    raise UpstreamError('音频服务器暂时不可用')
                handler.send_response(response.status)
                for key in ('Content-Type', 'Content-Length', 'Content-Range', 'Accept-Ranges'):
                    val = response.headers.get(key)
                    if key == 'Content-Type' and (not val or 'octet-stream' in val.lower()) and getattr(response, 'fallback_content_type', ''):
                        val = response.fallback_content_type
                    if val:
                        handler.send_header(key, val)
                handler.send_header('Cache-Control', 'no-store')
                handler.send_header('Access-Control-Allow-Origin', '*')
                handler.send_header('Access-Control-Expose-Headers', 'Content-Range, Accept-Ranges, Content-Length')
                handler.send_header('Connection', 'close')
                handler.close_connection = True
                handler.end_headers()
                handler._sent = True
                while True:
                    chunk = response.read(64 * 1024)
                    if not chunk:
                        break
                    handler.wfile.write(chunk)
            finally:
                response.close()
            return True
        else:
            handler._json({'ok': False, 'error': '播放器接口不存在'}, 404)
            return True
        handler._json(result)
    except (ValueError, TypeError, UnicodeError) as exc:
        if not handler._sent:
            handler._json({'ok': False, 'error': '播放器请求无效：' + str(exc)}, 400)
    except Exception:
        if not handler._sent:
            handler._json({'ok': False, 'error': '播放器服务暂时不可用，请稍后重试'}, 502)
        else:
            handler.close_connection = True
    return True
