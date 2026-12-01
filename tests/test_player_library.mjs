import test from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';

const require = createRequire(import.meta.url);
const { createLibraryStore, sanitizeTrack } = require('../workbench/player-library.js');

function memAdapter(initial = null) {
  let saved = initial;
  return {
    load: () => saved,
    save: data => { saved = JSON.parse(JSON.stringify(data)); },
    peek: () => saved,
  };
}

test('sanitizeTrack 过滤恶意协议封面与本地临时 blob', () => {
  assert.equal(sanitizeTrack({ title: '本地', localUrl: 'blob:http://127.0.0.1/1' }), null);
  const t = sanitizeTrack({ title: '晴天', artist: '周杰伦', cover: 'javascript:alert(1)' });
  assert.equal(t.title, '晴天');
  assert.equal(t.cover, '');
  const ok = sanitizeTrack({ title: '晴天', artist: '周杰伦', cover: 'https://y.gtimg.cn/a.jpg' });
  assert.equal(ok.cover, 'https://y.gtimg.cn/a.jpg');
});

test('喜欢收藏、取消收藏与持久化适配器', () => {
  const adapter = memAdapter();
  const store = createLibraryStore(adapter);
  const song = { key: 'qq::1', title: '发如雪', artist: '周杰伦', album: '十一月的萧邦', cover: 'https://a/b.jpg' };

  assert.equal(store.toggleLike(song), true);
  assert.equal(store.isLiked('qq::1'), true);
  assert.equal(adapter.peek().likes.length, 1);

  assert.equal(store.toggleLike(song), false);
  assert.equal(store.isLiked('qq::1'), false);
  assert.equal(adapter.peek().likes.length, 0);
});

test('自建歌单 CRUD、去重与播放历史排序', () => {
  const adapter = memAdapter();
  const store = createLibraryStore(adapter);
  const pl = store.createPlaylist('深夜黑胶');
  assert.ok(pl && pl.id);
  assert.equal(store.renamePlaylist(pl.id, '深夜黑胶精选'), true);

  const s1 = { key: 'qq::1', title: '晴天', artist: '周杰伦' };
  const s2 = { key: 'qq::2', title: '稻香', artist: '周杰伦' };
  assert.equal(store.addToPlaylist(pl.id, s1), true);
  assert.equal(store.addToPlaylist(pl.id, s1), false); // 去重
  assert.equal(store.addToPlaylist(pl.id, s2), true);

  store.recordHistory(s1);
  store.recordHistory(s2);
  store.recordHistory(s1);
  const snap = store.getSnapshot();
  assert.deepEqual(snap.history.map(x => x.key), ['qq::1', 'qq::2']);
  assert.equal(snap.playlists[0].name, '深夜黑胶精选');
  assert.equal(snap.playlists[0].tracks.length, 2);

  assert.equal(store.removeFromPlaylist(pl.id, 'qq::1'), true);
  assert.equal(store.getSnapshot().playlists[0].tracks.length, 1);
  assert.equal(store.deletePlaylist(pl.id), true);
  assert.equal(store.getSnapshot().playlists.length, 0);
});

test('JSON 备份导出与合并导入', () => {
  const sA = createLibraryStore(memAdapter());
  sA.toggleLike({ key: 'qq::1', title: '晴天', artist: '周杰伦' });
  const plA = sA.createPlaylist('收藏');
  sA.addToPlaylist(plA.id, { key: 'qq::2', title: '搁浅', artist: '周杰伦' });
  const json = sA.exportJson();

  const sB = createLibraryStore(memAdapter());
  sB.toggleLike({ key: 'qq::3', title: '十年', artist: '陈奕迅' });
  const merged = sB.importJson(json);
  assert.equal(merged.likes.length, 2);
  assert.equal(merged.playlists.length, 1);
  assert.equal(merged.playlists[0].tracks[0].title, '搁浅');
});
