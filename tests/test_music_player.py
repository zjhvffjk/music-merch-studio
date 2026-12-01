"""Offline tests: original mock scripts, temporary data and injected networking."""
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
from pathlib import Path
import socket
import sys
import tempfile
import threading
import unittest
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'workbench'))
import music_player_service as player


def script(result="'https://example.com/audio.mp3'", platforms=None):
    platforms = platforms or {'wy': {'name': 'Mock', 'actions': ['musicUrl'], 'qualitys': ['128k', '320k']}}
    return ('/**\n * @name Legal Mock\n * @version 1.2\n * @description Test fixture\n */\n'
            'lx.on(lx.EVENT_NAMES.request, async ({source,action,info}) => {'
            "if(action!=='musicUrl'||info.musicInfo.name!=='Song') throw Error('mapping');"
            f'return {result};' + '});\n'
            'lx.send(lx.EVENT_NAMES.inited,' + json.dumps({'sources': platforms}) + ');')


class Response:
    def __init__(self, body=b'abc', status=206, headers=None):
        self.body = io.BytesIO(body)
        self.status = status
        self.headers = headers or {'Content-Type': 'audio/mpeg', 'Content-Range': 'bytes 2-4/10', 'Content-Length': str(len(body))}
        self.closed = False

    def read(self, size=-1):
        return self.body.read(size)

    def close(self):
        self.closed = True


class PlayerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.service = player.PlayerService(self.temp.name, validator=lambda url: None)

    def add(self, code=None):
        return self.service.import_source({'code': code or script()})['source']

    def test_inspect_import_persistence_toggle_delete(self):
        source = self.add()
        self.assertEqual(source['name'], 'Legal Mock')
        self.assertEqual(source['version'], '1.2')
        self.assertEqual(source['platforms'][0]['id'], 'wy')
        self.assertTrue(self.service._script(source['id']).exists())
        second = player.PlayerService(self.temp.name)
        self.assertEqual(second.sources()['sources'], [source])
        self.assertFalse(self.service.toggle({'id': source['id'], 'enabled': False})['source']['enabled'])
        self.assertEqual(self.service.resolve({'title': 'Song'}), player.UNRESOLVED)
        self.service.delete(source['id'])
        self.assertFalse(self.service._script(source['id']).exists())
        self.assertEqual(self.service.sources()['sources'], [])

    def test_array_sources_and_async_init(self):
        source = self.add("setTimeout(()=>lx.send('inited',{sources:[{id:'tx',actions:['musicUrl']}]}),10)")
        self.assertEqual(source['platforms'][0]['id'], 'tx')

    def test_bad_import_cleanup(self):
        for code in (' ', 'syntax !', "lx.send('inited',{})", "lx.send('inited',{sources:[]})"):
            with self.subTest(code=code), self.assertRaises(ValueError):
                self.service.import_source({'code': code})
        self.assertEqual(list((Path(self.temp.name) / 'scripts').glob('*.js')), [])

    def test_resolve_script_and_platform_fallback_mapping(self):
        self.add(script("Promise.reject(Error('miss'))"))
        source = self.add(script("source==='tx' ? 'https://example.com/'+info.musicInfo.id+'.mp3' : Promise.reject(Error('miss'))",
                                 {'wy': {}, 'tx': {'qualitys': ['320k']}}))
        result = self.service.resolve({'title': 'Song', 'artist': 'Artist', 'source': 'netease', 'songId': '42'})
        self.assertTrue(result['ok'])
        self.assertEqual(result['url'], 'https://example.com/42.mp3')
        self.assertEqual(result['sourceId'], source['id'])
        self.assertEqual(result['quality'], '320k')
        self.assertIn('token=', result['streamUrl'])

    def test_unresolved_and_invalid_url(self):
        self.assertEqual(self.service.resolve({}), player.UNRESOLVED)
        self.add(script("'file:///etc/passwd'"))
        self.assertEqual(self.service.resolve({'title': 'Song'}), player.UNRESOLVED)

    def test_vm_no_host_globals_or_constructor_escape(self):
        code = """
        if(typeof process!=='undefined'||typeof require!=='undefined'||typeof __bridge!=='undefined') throw Error('host leak');
        for(const fn of [lx.request,lx.utils.crypto.md5,setTimeout]) {
          let escaped=false;
          try {fn.constructor('return process')();escaped=true;} catch {}
          if(escaped) throw Error('constructor escape');
        }
        try {lx.utils.buffer.from(null);} catch(e) {
          let escaped=false; try {e.constructor.constructor('return process')();escaped=true;} catch {}
          if(escaped) throw Error('host error leak');
        }
        if(lx.utils.crypto.md5('abc')!=='900150983cd24fb0d6963f7d28e17f72') throw Error('md5');
        if(lx.utils.buffer.bufToString(lx.utils.buffer.from('abc'))!=='abc') throw Error('buffer');
        lx.send('inited',{sources:['wy']});
        """
        self.assertTrue(self.add(code)['enabled'])

    def test_vm_sync_timeout(self):
        with self.assertRaisesRegex(ValueError, 'timed out|超时'):
            self.add('while(true) {}')

    def test_lx_network_rejects_loopback(self):
        code = "lx.request('http://127.0.0.1:1',{},(err)=>{if(!err) throw Error('allowed');lx.send('inited',{sources:['wy']});});"
        self.assertTrue(self.add(code)['enabled'])

    def test_stream_tokens_range_expiry_headers(self):
        response = Response()
        calls = []
        self.service.opener = lambda url, **kw: (calls.append((url, kw)) or response)
        token = self.service._token('https://example.com/a', {'Referer': 'https://example.com', 'Host': 'localhost', 'Cookie': 'x\r\ny'}, 'source')
        self.assertIs(self.service.stream(token, 'bytes=2-4'), response)
        self.assertEqual(calls[0][1]['headers'], {'Referer': 'https://example.com', 'Range': 'bytes=2-4'})
        for bad in ('', token + 'x', 'https://example.com/a'):
            with self.assertRaises(ValueError):
                self.service.stream(bad)
        with self.assertRaises(ValueError):
            self.service.stream(token, 'bytes=0-1,3-4')
        self.service.tokens[token]['expires'] = 0
        with self.assertRaises(ValueError):
            self.service.stream(token)

    def test_ssrf_private_mixed_dns_and_rebinding(self):
        for ip in ('127.0.0.1', '10.1.1.1', '169.254.169.254', '100.64.0.1', '::1', '::ffff:127.0.0.1', '224.0.0.1'):
            with self.subTest(ip=ip), patch.object(socket, 'getaddrinfo', return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, '', (ip, 80))]):
                with self.assertRaises(ValueError):
                    player.public_target('http://example.com/x')
        public = (socket.AF_INET, socket.SOCK_STREAM, 6, '', ('93.184.216.34', 80))
        private = (socket.AF_INET, socket.SOCK_STREAM, 6, '', ('127.0.0.1', 80))
        with patch.object(socket, 'getaddrinfo', return_value=[public, private]), self.assertRaises(ValueError):
            player.public_target('https://example.com')
        token = self.service._token('https://example.com', {}, 'id')
        self.service.validator = player.public_target
        with patch.object(socket, 'getaddrinfo', return_value=[private]), self.assertRaises(ValueError):
            self.service.stream(token)

    def test_connection_pins_validated_ip_and_blocks_redirect(self):
        public = (socket.AF_INET, socket.SOCK_STREAM, 6, '', ('93.184.216.34', 80))
        private = (socket.AF_INET, socket.SOCK_STREAM, 6, '', ('127.0.0.1', 80))
        sock = MagicMock()
        connection = MagicMock()
        upstream = MagicMock(status=200)
        connection.getresponse.return_value = upstream
        with patch.object(socket, 'getaddrinfo', return_value=[public]) as lookup, \
                patch.object(socket, 'socket', return_value=sock), \
                patch.object(player.http.client, 'HTTPConnection', return_value=connection):
            response = player.open_public('http://audio.example/test')
            sock.connect.assert_called_once_with(('93.184.216.34', 80))
            self.assertEqual(lookup.call_count, 1)
            self.assertIs(connection.sock, sock)
            response.close()
        upstream.status = 302
        upstream.getheader.return_value = 'http://127.0.0.1/admin'
        with patch.object(socket, 'getaddrinfo', side_effect=[[public], [private]]), \
                patch.object(socket, 'socket', return_value=sock), \
                patch.object(player.http.client, 'HTTPConnection', return_value=connection), \
                self.assertRaises(ValueError):
            player.open_public('http://audio.example/test')

    def test_resolve_maps_every_music_field_and_headers(self):
        code = script("({url:'https://example.com/a',headers:{Referer:'https://example.com'},quality:info.type})")
        code = code.replace("return ({url:", "if(source!=='wy'||info.musicInfo.singer!=='Artist'||info.musicInfo.albumName!=='Album'||info.musicInfo.songmid!=='123'||info.musicInfo.hash!=='123'||info.musicInfo.id!=='123') throw Error('fields');return ({url:")
        self.add(code)
        result = self.service.resolve({'title': 'Song', 'artist': 'Artist', 'album': 'Album', 'songId': '123', 'source': 'netease', 'quality': '320k'})
        self.assertTrue(result['ok'])
        self.assertEqual(result['quality'], '320k')
        token = parse_qs(urlsplit(result['streamUrl']).query)['token'][0]
        self.assertEqual(self.service.tokens[token]['headers'], {'Referer': 'https://example.com'})

    def test_missing_initialization_times_out(self):
        with self.assertRaisesRegex(ValueError, '超时'):
            self.add('const neverInitialized = true;')

    def test_lyrics_failures_and_public_results(self):
        def failure(*a, **kw):
            self.assertLessEqual(kw['timeout'], 5)
            raise TimeoutError()
        self.service.opener = failure
        self.assertEqual(self.service.lyrics({'title': 'x', 'source': 'netease', 'songId': '1'}), player.EMPTY_LYRICS)
        self.service.opener = lambda *a, **kw: Response(b'{bad', 200)
        self.assertEqual(self.service.lyrics({}), player.EMPTY_LYRICS)
        response = Response(json.dumps({'lrc': {'lyric': '[00:01]Hi'}, 'tlyric': {'lyric': 'Hello'}}).encode(), 200)
        self.service.opener = lambda *a, **kw: response
        result = self.service.lyrics({'source': 'netease', 'songId': '1'})
        self.assertEqual(result['lrc'], '[00:01]Hi')
        self.assertEqual(result['provider'], 'netease')
        self.assertTrue(response.closed)

    def test_lyrics_non_netease_falls_back_to_netease_search(self):
        def opener(url, **kw):
            if 'search/get/web' in url:
                return Response(json.dumps({
                    'result': {'songs': [
                        {'id': 999, 'name': '晴天 (翻唱)', 'artists': [{'name': '路人'}]},
                        {'id': 186016, 'name': '晴天', 'artists': [{'name': '周杰伦'}]},
                    ]}
                }).encode(), 200)
            if 'api/song/lyric' in url and 'id=186016' in url:
                return Response(json.dumps({'lrc': {'lyric': '[00:01.00]故事的小黄花'}, 'tlyric': {'lyric': ''}}).encode(), 200)
            return Response(b'{}', 404)
        self.service.opener = opener
        result = self.service.lyrics({'source': 'qq', 'songId': '0039MnYb0qxYhV', 'title': '晴天', 'artist': '周杰伦'})
        self.assertEqual(result['provider'], 'netease')
        self.assertIn('故事的小黄花', result['lrc'])

    def test_bili_scoring_and_cache(self):
        orig = {'bvid': 'BV1orig', 'title': '周杰伦 - 晴天 官方原版 高音质', 'duration': '04:29', 'play': 100000}
        cover = {'bvid': 'BV1cov', 'title': '周杰伦 晴天 翻唱 Live 现场', 'duration': '04:30', 'play': 9000000}
        karaoke = {'bvid': 'BV1ktv', 'title': '晴天 周杰伦 伴奏 KTV', 'duration': '04:29', 'play': 500000}
        self.assertGreater(
            player.PlayerService._score_bili_candidate(orig, '晴天', '周杰伦'),
            player.PlayerService._score_bili_candidate(cover, '晴天', '周杰伦'),
        )
        self.assertGreater(
            player.PlayerService._score_bili_candidate(orig, '晴天', '周杰伦'),
            player.PlayerService._score_bili_candidate(karaoke, '晴天', '周杰伦'),
        )
        # 歌名自带 Remix 时不误伤 Remix 候选
        remix = {'bvid': 'BV1rmx', 'title': '周杰伦 稻香 (Remix摇滚版) 官方完整版', 'duration': '03:55', 'play': 50000}
        self.assertGreater(player.PlayerService._score_bili_candidate(remix, '稻香 (Remix摇滚版)', '周杰伦')[0], 100)

        calls = []
        def mock_open(url, **kw):
            calls.append(url)
            if 'finger/spi' in url:
                return Response(json.dumps({'data': {'b_3': 'testb3'}}).encode(), 200)
            if 'search/type' in url:
                return Response(json.dumps({'data': {'result': [cover, orig]}}).encode(), 200)
            if 'pagelist' in url:
                return Response(json.dumps({'data': [{'cid': 12345}]}).encode(), 200)
            if 'playurl' in url:
                return Response(json.dumps({'data': {'dash': {'audio': [{'bandwidth': 192000, 'baseUrl': 'https://cdn.example.com/a.m4s', 'mimeType': 'audio/mp4'}]}}}).encode(), 200)
            return Response(b'{}', 404)

        svc = player.PlayerService(self.temp.name, opener=mock_open, validator=lambda url: None, enable_builtin_fallback=True)
        r1 = svc.resolve({'title': '晴天', 'artist': '周杰伦'})
        self.assertTrue(r1['ok'])
        self.assertEqual(r1['bvid'], 'BV1orig')
        first_call_count = len(calls)
        r2 = svc.resolve({'title': '晴天', 'artist': '周杰伦'})
        self.assertTrue(r2['ok'])
        self.assertTrue(r2.get('cached'))
        self.assertEqual(len(calls), first_call_count)

    def test_fake_ip_domain_vs_literal_and_proxy_redirect_ssrf(self):
        fake_v4 = (socket.AF_INET, socket.SOCK_STREAM, 6, '', ('198.18.0.42', 443))
        fake_v6 = (socket.AF_INET6, socket.SOCK_STREAM, 6, '', ('2001:2::42', 443, 0, 0))
        # 真实域名命中 Clash Fake-IP 放行；IP 字面量或保留后缀一律拦截
        with patch.object(socket, 'getaddrinfo', return_value=[fake_v4]):
            player.public_target('https://api.bilibili.com/x/test')
        with patch.object(socket, 'getaddrinfo', return_value=[fake_v6]):
            player.public_target('https://api.bilibili.com/x/test')
        for bad_url in ('http://198.18.0.42/test', 'http://[2001:2::42]/test', 'http://printer.home/a', 'http://internal.corp/b'):
            with self.subTest(bad_url=bad_url), patch.object(socket, 'getaddrinfo', return_value=[fake_v4]):
                with self.assertRaises(ValueError):
                    player.public_target(bad_url)
        # _SafeRedirectHandler 跟随 302 指向 127.0.0.1 时必须抛出 ValueError 阻断 SSRF
        handler = player._SafeRedirectHandler()
        orig_req = player.urllib.request.Request('https://api.bilibili.com/start', headers={'Cookie': 'secret=1', 'Range': 'bytes=0-10'})
        private = (socket.AF_INET, socket.SOCK_STREAM, 6, '', ('127.0.0.1', 80))
        with patch.object(socket, 'getaddrinfo', return_value=[private]), self.assertRaises(ValueError):
            handler.redirect_request(orig_req, None, 302, 'Found', {}, 'http://127.0.0.1/admin')
        # 跟随到公网重定向时，必须剥离 Cookie 头
        public = (socket.AF_INET, socket.SOCK_STREAM, 6, '', ('93.184.216.34', 443))
        with patch.object(socket, 'getaddrinfo', return_value=[public]):
            next_req = handler.redirect_request(orig_req, None, 302, 'Found', {}, 'https://cdn.example.com/a.m4s')
            self.assertNotIn('Cookie', next_req.headers)
            self.assertEqual(next_req.headers.get('Range'), 'bytes=0-10')

    def test_import_source_url_and_import_link(self):
        # 1. import_source_url：安全拉取远程 LX 脚本并校验入库
        self.service.opener = lambda url, **kw: Response(script().encode('utf-8'), 200)
        res = self.service.import_source_url({'url': 'https://example.com/my-source.js'})
        self.assertTrue(res['ok'])
        self.assertEqual(res['source']['name'], 'Legal Mock')

        # 2. import_link：网易云歌单链接解析
        def mock_link_open(url, **kw):
            if 'playlist/detail' in url:
                return Response(json.dumps({
                    'playlist': {
                        'name': '深夜循环',
                        'tracks': [{'id': 186016, 'name': '晴天', 'ar': [{'name': '周杰伦'}], 'al': {'name': '叶惠美', 'picUrl': 'https://p1.music.126.net/a.jpg'}}]
                    }
                }).encode('utf-8'), 200)
            if 'web-interface/view' in url:
                return Response(json.dumps({
                    'data': {
                        'title': '周杰伦合集',
                        'pic': 'http://i0.hdslb.com/a.jpg',
                        'owner': {'name': '音乐UP'},
                        'pages': [{'page': 1, 'part': '晴天'}, {'page': 2, 'part': '稻香'}],
                    }
                }).encode('utf-8'), 200)
            return Response(b'{}', 404)

        self.service.opener = mock_link_open
        ne = self.service.import_link({'url': 'https://music.163.com/#/playlist?id=123456'})
        self.assertTrue(ne['ok'])
        self.assertEqual(ne['name'], '深夜循环')
        self.assertEqual(ne['tracks'][0]['title'], '晴天')

        bili = self.service.import_link({'url': 'https://www.bilibili.com/video/BV1xx411c7mD'})
        self.assertTrue(bili['ok'])
        self.assertEqual(len(bili['tracks']), 2)
        self.assertEqual(bili['tracks'][0]['cover'], 'https://i0.hdslb.com/a.jpg')

        with self.assertRaises(ValueError):
            self.service.import_link({'url': 'https://unknown.example.com/abc'})


class RoutesTests(unittest.TestCase):
    setUp = PlayerTests.setUp
    # One real temporary HTTP server exercises framing, 206 and both delete forms.
    def test_http_contract(self):
        service = self.service
        class Handler(BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'
            def log_message(self, *args): pass
            def _json(self, data, code=200):
                raw = json.dumps(data).encode()
                self.send_response(code)
                self.send_header('Content-Length', str(len(raw)))
                self.end_headers()
                self._sent = True
                self.wfile.write(raw)
            def dispatch(self):
                self._sent = False
                parsed = urlsplit(self.path)
                player.handle(self, parsed.path, parse_qs(parsed.query), self.command)
            do_GET = do_POST = do_DELETE = do_OPTIONS = dispatch
        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        with patch.object(player, 'SERVICE', service):
            thread.start()
            try:
                def req(method, path, body=None, headers=None):
                    connection = http.client.HTTPConnection(*server.server_address, timeout=5)
                    connection.request(method, path, json.dumps(body) if body is not None else None, headers or {})
                    response = connection.getresponse()
                    result = response.status, dict(response.headers), response.read()
                    connection.close()
                    return result
                status, _, data = req('POST', '/api/player/sources/import', {'code': script()})
                self.assertEqual(status, 200)
                source = json.loads(data)['source']
                status, _, data = req('POST', '/api/player/resolve', {'title': 'Song'})
                self.assertEqual(status, 200)
                stream_url = json.loads(data)['streamUrl']
                service.opener = lambda *a, **kw: Response()
                status, headers, data = req('GET', stream_url, headers={'Range': 'bytes=2-4'})
                self.assertEqual((status, data), (206, b'abc'))
                self.assertEqual(headers['Content-Range'], 'bytes 2-4/10')
                self.assertEqual(req('GET', '/api/player/stream?url=http://127.0.0.1')[0], 400)
                self.assertEqual(req('POST', '/api/player/sources/toggle', {'id': source['id'], 'enabled': False})[0], 200)
                self.assertEqual(req('DELETE', '/api/player/sources/'+source['id'])[0], 200)
                self.assertEqual(req('POST', '/api/player/sources/delete', {'id': source['id']})[0], 200)
                self.assertEqual(req('POST', '/api/player/sources/import', {'code': 'bad !'})[0], 400)
                self.assertEqual(req('OPTIONS', '/api/player/sources/x')[1]['Access-Control-Allow-Methods'], 'GET, POST, DELETE, OPTIONS')
                self.assertEqual(req('POST', '/api/player/resolve', {})[0], 200)
            finally:
                server.shutdown()
                server.server_close()
                thread.join()


if __name__ == '__main__':
    unittest.main()
