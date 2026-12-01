/* ==========================================================================
   拾音工坊 · 模块 C：喜欢 + 自建歌单 + 最近播放历史 + 存储适配器
   - 存储层抽象为 StorageAdapter，本地默认 localStorage，第二期可无缝切后端账号存储
   - 支持歌单 JSON 导出 / 导入合并、一键送入拾音工坊批量制作周边
   ========================================================================== */
(function (root) {
  'use strict';

  const STORAGE_KEY = 'fold-music-library-v1';
  const MAX_HISTORY = 100;
  const MAX_PLAYLISTS = 40;
  const MAX_TRACKS_PER_LIST = 300;

  function safeUrl(raw) {
    const s = String(raw || '').trim();
    if (!s) return '';
    if (/^https?:\/\//i.test(s)) return s;
    if (s.startsWith('/') && !s.startsWith('//')) return s;
    return '';
  }

  function sanitizeTrack(raw) {
    if (!raw || typeof raw !== 'object' || typeof raw.title !== 'string' || !raw.title.trim()) return null;
    if (raw.localUrl) return null; // 本地临时 blob 不持久化到歌单
    const title = raw.title.trim().slice(0, 200);
    const artist = typeof raw.artist === 'string' ? raw.artist.trim().slice(0, 200) : '';
    const album = typeof raw.album === 'string' ? raw.album.trim().slice(0, 200) : '';
    const songId = typeof raw.songId === 'string' ? raw.songId.trim().slice(0, 120) : String(raw.songId || '').slice(0, 120);
    const source = typeof raw.source === 'string' ? raw.source.trim().slice(0, 40) : '';
    const key = typeof raw.key === 'string' && raw.key.trim()
      ? raw.key.trim().slice(0, 300)
      : `${source || 'auto'}::${songId || (title + '::' + artist)}`;
    return {
      key,
      title,
      artist,
      album,
      cover: safeUrl(raw.cover),
      songId,
      source,
    };
  }

  function defaultData() {
    return { version: 1, likes: [], playlists: [], history: [] };
  }

  function normalizeData(raw) {
    const out = defaultData();
    if (!raw || typeof raw !== 'object') return out;
    const dedup = (arr, limit) => {
      const seen = new Set();
      const res = [];
      for (const item of Array.isArray(arr) ? arr : []) {
        const t = sanitizeTrack(item);
        if (!t || seen.has(t.key)) continue;
        seen.add(t.key);
        res.push(t);
        if (res.length >= limit) break;
      }
      return res;
    };
    out.likes = dedup(raw.likes, MAX_TRACKS_PER_LIST);
    out.history = dedup(raw.history, MAX_HISTORY);
    if (Array.isArray(raw.playlists)) {
      const seenIds = new Set();
      for (const pl of raw.playlists) {
        if (!pl || typeof pl !== 'object' || typeof pl.name !== 'string' || !pl.name.trim()) continue;
        const id = typeof pl.id === 'string' && pl.id.trim()
          ? pl.id.trim().slice(0, 64)
          : 'pl_' + Math.random().toString(36).slice(2, 10);
        if (seenIds.has(id)) continue;
        seenIds.add(id);
        out.playlists.push({
          id,
          name: pl.name.trim().slice(0, 60),
          createdAt: Number.isFinite(pl.createdAt) ? pl.createdAt : Date.now(),
          tracks: dedup(pl.tracks, MAX_TRACKS_PER_LIST),
        });
        if (out.playlists.length >= MAX_PLAYLISTS) break;
      }
    }
    return out;
  }

  /**
   * 歌单/喜欢/历史核心存储工厂（纯逻辑，支持任意 StorageAdapter，便于单元测试与二期云同步）
   */
  function createLibraryStore(adapter) {
    let data = normalizeData(adapter?.load?.());
    const subs = new Set();

    function persist() {
      try { adapter?.save?.(data); } catch (_) {}
      subs.forEach(fn => { try { fn(data); } catch (_) {} });
    }

    return {
      subscribe(fn) { subs.add(fn); return () => subs.delete(fn); },
      getSnapshot() { return JSON.parse(JSON.stringify(data)); },
      isLiked(key) { return Boolean(key && data.likes.some(t => t.key === key)); },
      toggleLike(rawTrack) {
        const t = sanitizeTrack(rawTrack);
        if (!t) return false;
        const idx = data.likes.findIndex(x => x.key === t.key);
        if (idx >= 0) {
          data.likes.splice(idx, 1);
          persist();
          return false;
        }
        data.likes.unshift(t);
        if (data.likes.length > MAX_TRACKS_PER_LIST) data.likes.length = MAX_TRACKS_PER_LIST;
        persist();
        return true;
      },
      recordHistory(rawTrack) {
        const t = sanitizeTrack(rawTrack);
        if (!t) return;
        data.history = [t, ...data.history.filter(x => x.key !== t.key)].slice(0, MAX_HISTORY);
        persist();
      },
      clearHistory() {
        data.history = [];
        persist();
      },
      createPlaylist(name) {
        const clean = String(name || '').trim().slice(0, 60);
        if (!clean || data.playlists.length >= MAX_PLAYLISTS) return null;
        const pl = {
          id: 'pl_' + Date.now().toString(36) + '_' + Math.random().toString(36).slice(2, 6),
          name: clean,
          createdAt: Date.now(),
          tracks: [],
        };
        data.playlists.unshift(pl);
        persist();
        return pl;
      },
      renamePlaylist(id, name) {
        const clean = String(name || '').trim().slice(0, 60);
        const pl = data.playlists.find(p => p.id === id);
        if (!pl || !clean) return false;
        pl.name = clean;
        persist();
        return true;
      },
      deletePlaylist(id) {
        const before = data.playlists.length;
        data.playlists = data.playlists.filter(p => p.id !== id);
        if (data.playlists.length !== before) { persist(); return true; }
        return false;
      },
      addToPlaylist(id, rawTrack) {
        const pl = data.playlists.find(p => p.id === id);
        const t = sanitizeTrack(rawTrack);
        if (!pl || !t) return false;
        if (pl.tracks.some(x => x.key === t.key)) return false;
        if (pl.tracks.length >= MAX_TRACKS_PER_LIST) return false;
        pl.tracks.push(t);
        persist();
        return true;
      },
      removeFromPlaylist(id, key) {
        const pl = data.playlists.find(p => p.id === id);
        if (!pl) return false;
        const before = pl.tracks.length;
        pl.tracks = pl.tracks.filter(t => t.key !== key);
        if (pl.tracks.length !== before) { persist(); return true; }
        return false;
      },
      exportJson() {
        return JSON.stringify(data, null, 2);
      },
      importJson(text) {
        const parsed = normalizeData(JSON.parse(String(text || '')));
        // 合并导入：保留已有条目并去重追加
        const mergeTracks = (base, incoming, limit) => {
          const seen = new Set(base.map(t => t.key));
          const res = base.slice();
          for (const t of incoming) {
            if (!seen.has(t.key) && res.length < limit) {
              seen.add(t.key);
              res.push(t);
            }
          }
          return res;
        };
        data.likes = mergeTracks(data.likes, parsed.likes, MAX_TRACKS_PER_LIST);
        data.history = mergeTracks(data.history, parsed.history, MAX_HISTORY);
        for (const pl of parsed.playlists) {
          const existing = data.playlists.find(p => p.name === pl.name);
          if (existing) {
            existing.tracks = mergeTracks(existing.tracks, pl.tracks, MAX_TRACKS_PER_LIST);
          } else if (data.playlists.length < MAX_PLAYLISTS) {
            data.playlists.push(pl);
          }
        }
        persist();
        return this.getSnapshot();
      },
    };
  }

  if (typeof module !== 'undefined' && module.exports) {
    module.exports = { createLibraryStore, sanitizeTrack, normalizeData };
    return;
  }

  // ---------- 浏览器 UI 挂载 ----------
  const localAdapter = {
    load() {
      try {
        const raw = localStorage.getItem(STORAGE_KEY);
        return raw ? JSON.parse(raw) : null;
      } catch (_) { return null; }
    },
    save(payload) {
      try { localStorage.setItem(STORAGE_KEY, JSON.stringify(payload)); } catch (_) {}
    },
  };

  const store = createLibraryStore(localAdapter);
  let drawerEl = null;
  let activeTab = 'likes'; // likes | playlists | history
  let selectedPlaylistId = '';
  let importInputEl = null;

  function esc(s) {
    return window.WorkbenchPlayer?.escHtml
      ? window.WorkbenchPlayer.escHtml(s)
      : String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  }

  function toast(msg) {
    window.WorkbenchPlayer?.showToast?.(msg);
  }

  function syncLikeButtons() {
    const cur = window.WorkbenchPlayer?.getCurrentTrack?.();
    const liked = Boolean(cur && store.isLiked(cur.key));
    const btn = document.getElementById('mpLikeBtn');
    if (btn) {
      btn.classList.toggle('is-active', liked);
      const icon = liked ? '♥' : '♡';
      if (btn.textContent !== icon) btn.textContent = icon;
      btn.title = liked ? '取消喜欢' : '收藏到我喜欢的音乐';
    }
    const immBtn = document.getElementById('mpiLikeBtn');
    if (immBtn) {
      immBtn.classList.toggle('is-active', liked);
      immBtn.textContent = liked ? '♥ 已喜欢' : '♡ 喜欢';
    }
  }

  function renderTrackListHtml(tracks, { removable = false, playlistId = '' } = {}) {
    if (!tracks.length) {
      return '<div class="mp-lyric-line">这里还没有歌曲，听歌时点 ♡ 或「＋歌单」即可收藏</div>';
    }
    return tracks.map((t, i) => `
      <div class="mp-q-item" data-lib-play="${i}">
        <div class="mp-q-item__info">
          <b>${esc(t.title)}</b>
          <small>${esc([t.artist, t.album].filter(Boolean).join(' · ') || '在线曲目')}</small>
        </div>
        <button type="button" class="mp-icon-btn" data-lib-merch="${i}" title="做成音乐周边">✦</button>
        ${removable ? `<button type="button" class="mp-icon-btn" data-lib-rm="${esc(t.key)}" data-pl-id="${esc(playlistId)}" title="移除">×</button>` : ''}
      </div>`).join('');
  }

  function renderDrawer() {
    if (!drawerEl) return;
    const snap = store.getSnapshot();
    drawerEl.querySelectorAll('[data-lib-tab]').forEach(b => {
      b.classList.toggle('is-active', b.dataset.libTab === activeTab);
    });
    const body = drawerEl.querySelector('.mp-lib-body');
    if (!body) return;

    if (activeTab === 'likes') {
      const tracks = snap.likes;
      body.innerHTML = `
        <div class="mp-lib-bar">
          <span>共 ${tracks.length} 首喜欢</span>
          <div class="mp-btn-row">
            <button type="button" class="mp-pill-btn" data-lib-playall="likes" ${tracks.length ? '' : 'disabled'}>▶ 播放全部</button>
            <button type="button" class="mp-pill-btn is-active" data-lib-batch="likes" ${tracks.length ? '' : 'disabled'}>✦ 整单做周边</button>
          </div>
        </div>
        <div class="mp-lib-list">${renderTrackListHtml(tracks, { removable: true, playlistId: '__likes__' })}</div>`;
    } else if (activeTab === 'history') {
      const tracks = snap.history;
      body.innerHTML = `
        <div class="mp-lib-bar">
          <span>最近播放 ${tracks.length} 首</span>
          <div class="mp-btn-row">
            <button type="button" class="mp-pill-btn" data-lib-playall="history" ${tracks.length ? '' : 'disabled'}>▶ 播放全部</button>
            <button type="button" class="mp-pill-btn" data-lib-clear-hist ${tracks.length ? '' : 'disabled'}>清空历史</button>
          </div>
        </div>
        <div class="mp-lib-list">${renderTrackListHtml(tracks)}</div>`;
    } else {
      // 自建歌单
      if (!selectedPlaylistId && snap.playlists.length) selectedPlaylistId = snap.playlists[0].id;
      const curPl = snap.playlists.find(p => p.id === selectedPlaylistId) || null;
      const curTrack = window.WorkbenchPlayer?.getCurrentTrack?.();
      body.innerHTML = `
        <div class="mp-lib-create">
          <input type="text" id="mpNewPlName" class="mp-lib-input" placeholder="输入新歌单名称…" maxlength="60">
          <button type="button" class="mp-pill-btn is-active" id="mpCreatePlBtn">＋ 新建歌单</button>
        </div>
        <div class="mp-lib-create">
          <input type="url" id="mpLinkImportInput" class="mp-lib-input" placeholder="粘贴网易云歌单或 B 站视频/合集链接…">
          <button type="button" class="mp-pill-btn" id="mpLinkImportBtn">链接导入</button>
        </div>
        <div class="mp-lib-pl-chips">
          ${snap.playlists.map(p => `<button type="button" class="mp-pill-btn${p.id === curPl?.id ? ' is-active' : ''}" data-select-pl="${esc(p.id)}">${esc(p.name)} (${p.tracks.length})</button>`).join('') || '<span style="font-size:12px;color:var(--mp-ink-2)">还没有自建歌单，在上方输入名称创建一个吧</span>'}
        </div>
        ${curPl ? `
          <div class="mp-lib-bar">
            <b>${esc(curPl.name)} · ${curPl.tracks.length} 首</b>
            <div class="mp-btn-row">
              ${curTrack && !curTrack.localUrl ? `<button type="button" class="mp-pill-btn" data-add-cur-pl="${esc(curPl.id)}">＋ 收录当前歌曲</button>` : ''}
              <button type="button" class="mp-pill-btn" data-lib-playall="${esc(curPl.id)}" ${curPl.tracks.length ? '' : 'disabled'}>▶ 播放</button>
              <button type="button" class="mp-pill-btn is-active" data-lib-batch="${esc(curPl.id)}" ${curPl.tracks.length ? '' : 'disabled'}>✦ 整单做周边</button>
              <button type="button" class="mp-pill-btn" data-del-pl="${esc(curPl.id)}">删歌单</button>
            </div>
          </div>
          <div class="mp-lib-list">${renderTrackListHtml(curPl.tracks, { removable: true, playlistId: curPl.id })}</div>
        ` : ''}`;
    }

    // 绑定列表内事件
    const getActiveTracks = () => {
      if (activeTab === 'likes') return snap.likes;
      if (activeTab === 'history') return snap.history;
      return (snap.playlists.find(p => p.id === selectedPlaylistId)?.tracks) || [];
    };

    body.querySelectorAll('[data-lib-play]').forEach(el => {
      el.addEventListener('click', e => {
        if (e.target.closest('button')) return;
        const tracks = getActiveTracks();
        window.WorkbenchPlayer?.playQueue?.(tracks, Number(el.dataset.libPlay));
      });
    });
    body.querySelectorAll('[data-lib-merch]').forEach(btn => {
      btn.addEventListener('click', e => {
        e.stopPropagation();
        const t = getActiveTracks()[Number(btn.dataset.libMerch)];
        if (t) {
          closeDrawer();
          window.WorkbenchPlayer?.makeMerchForTrack?.(t);
        }
      });
    });
    body.querySelectorAll('[data-lib-rm]').forEach(btn => {
      btn.addEventListener('click', e => {
        e.stopPropagation();
        const key = btn.dataset.libRm;
        const plId = btn.dataset.plId;
        if (plId === '__likes__') {
          const hit = snap.likes.find(t => t.key === key);
          if (hit) store.toggleLike(hit);
        } else if (plId) {
          store.removeFromPlaylist(plId, key);
        }
      });
    });
    body.querySelectorAll('[data-lib-playall]').forEach(btn => {
      btn.addEventListener('click', () => {
        const tracks = getActiveTracks();
        if (tracks.length) window.WorkbenchPlayer?.playQueue?.(tracks, 0);
      });
    });
    body.querySelectorAll('[data-lib-batch]').forEach(btn => {
      btn.addEventListener('click', () => {
        const tracks = getActiveTracks();
        const label = activeTab === 'likes'
          ? '我喜欢的音乐'
          : (snap.playlists.find(p => p.id === selectedPlaylistId)?.name || '自建歌单');
        if (tracks.length) {
          closeDrawer();
          window.WorkbenchPlayer?.makeMerchForTracks?.(label, tracks);
        }
      });
    });
    body.querySelector('[data-lib-clear-hist]')?.addEventListener('click', () => {
      store.clearHistory();
      toast('已清空播放历史');
    });
    body.querySelector('#mpCreatePlBtn')?.addEventListener('click', () => {
      const inp = body.querySelector('#mpNewPlName');
      const name = inp?.value?.trim();
      if (!name) { toast('请输入歌单名称'); return; }
      const pl = store.createPlaylist(name);
      if (pl) {
        selectedPlaylistId = pl.id;
        toast(`已创建歌单「${pl.name}」`);
      }
    });
    body.querySelector('#mpLinkImportBtn')?.addEventListener('click', async btnEv => {
      const inp = body.querySelector('#mpLinkImportInput');
      const url = inp?.value?.trim();
      if (!url) { toast('请先粘贴网易云歌单或 B 站链接'); return; }
      const btn = btnEv.currentTarget;
      btn.disabled = true;
      btn.textContent = '解析中…';
      try {
        const res = await fetch('/api/player/import-link', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ url }),
        });
        const data = await res.json();
        if (!res.ok || !data.ok || !Array.isArray(data.tracks) || !data.tracks.length) {
          toast(data.error || '未能从该链接解析出歌曲');
          return;
        }
        const pl = store.createPlaylist(data.name || '链接导入歌单');
        if (pl) {
          let added = 0;
          for (const t of data.tracks) {
            if (store.addToPlaylist(pl.id, t)) added++;
          }
          selectedPlaylistId = pl.id;
          if (inp) inp.value = '';
          toast(`已导入歌单「${pl.name}」（共 ${added} 首）`);
        }
      } catch (err) {
        toast('链接解析失败：' + (err.message || err));
      } finally {
        btn.disabled = false;
        btn.textContent = '链接导入';
      }
    });
    body.querySelectorAll('[data-select-pl]').forEach(btn => {
      btn.addEventListener('click', () => {
        selectedPlaylistId = btn.dataset.selectPl;
        renderDrawer();
      });
    });
    body.querySelector('[data-add-cur-pl]')?.addEventListener('click', btn => {
      const cur = window.WorkbenchPlayer?.getCurrentTrack?.();
      const id = btn.currentTarget.dataset.addCurPl;
      if (!cur) return;
      if (store.addToPlaylist(id, cur)) toast(`已将《${cur.title}》加入歌单`);
      else toast('这首歌已经在歌单里啦');
    });
    body.querySelector('[data-del-pl]')?.addEventListener('click', btn => {
      const id = btn.currentTarget.dataset.delPl;
      store.deletePlaylist(id);
      selectedPlaylistId = '';
      toast('已删除歌单');
    });
  }

  function buildDrawer() {
    if (drawerEl) return;
    importInputEl = document.createElement('input');
    importInputEl.type = 'file';
    importInputEl.accept = '.json,application/json';
    importInputEl.hidden = true;
    importInputEl.addEventListener('change', async () => {
      const f = importInputEl.files?.[0];
      if (!f) return;
      try {
        const text = await f.text();
        store.importJson(text);
        toast('歌单与收藏备份导入成功');
      } catch (_) {
        toast('导入失败：JSON 格式无效');
      } finally {
        importInputEl.value = '';
      }
    });
    document.body.appendChild(importInputEl);

    drawerEl = document.createElement('div');
    drawerEl.id = 'mpLibPopover';
    drawerEl.className = 'mp-popover mp-lib-popover';
    drawerEl.hidden = true;
    drawerEl.innerHTML = `
      <div class="mp-popover__head">
        <div class="mp-btn-row">
          <button type="button" class="mp-pill-btn is-active" data-lib-tab="likes">♥ 喜欢</button>
          <button type="button" class="mp-pill-btn" data-lib-tab="playlists">歌单</button>
          <button type="button" class="mp-pill-btn" data-lib-tab="history">历史</button>
        </div>
        <div class="mp-btn-row">
          <button type="button" class="mp-pill-btn" id="mpLibExportBtn" title="导出歌单备份 JSON">导出</button>
          <button type="button" class="mp-pill-btn" id="mpLibImportBtn" title="导入歌单备份 JSON">导入</button>
          <button type="button" class="mp-icon-btn" id="mpCloseLib">×</button>
        </div>
      </div>
      <div class="mp-popover__body mp-lib-body"></div>
    `;
    document.body.appendChild(drawerEl);

    drawerEl.querySelectorAll('[data-lib-tab]').forEach(b => {
      b.addEventListener('click', () => {
        activeTab = b.dataset.libTab;
        renderDrawer();
      });
    });
    drawerEl.querySelector('#mpCloseLib').addEventListener('click', closeDrawer);
    drawerEl.querySelector('#mpLibExportBtn').addEventListener('click', () => {
      const blob = new Blob([store.exportJson()], { type: 'application/json;charset=utf-8' });
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = 'fold-music-library-backup.json';
      a.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
      toast('已导出歌单与喜欢备份');
    });
    drawerEl.querySelector('#mpLibImportBtn').addEventListener('click', () => importInputEl.click());
  }

  function openDrawer(tab) {
    buildDrawer();
    if (tab) activeTab = tab;
    drawerEl.hidden = false;
    document.getElementById('mpLibBtn')?.classList.add('is-active');
    renderDrawer();
  }

  function closeDrawer() {
    if (drawerEl) drawerEl.hidden = true;
    document.getElementById('mpLibBtn')?.classList.remove('is-active');
  }

  function toggleDrawer(tab) {
    if (drawerEl && !drawerEl.hidden && (!tab || tab === activeTab)) closeDrawer();
    else openDrawer(tab);
  }

  function toggleLikeCurrent() {
    const cur = window.WorkbenchPlayer?.getCurrentTrack?.();
    if (!cur) { toast('请先播放一首歌'); return false; }
    if (cur.localUrl) { toast('本地临时音频暂不支持加入在线喜欢列表'); return false; }
    const liked = store.toggleLike(cur);
    toast(liked ? `已喜欢《${cur.title}》` : `已取消喜欢《${cur.title}》`);
    syncLikeButtons();
    return liked;
  }

  const DEFAULT_HOME_PICKS = [
    { key: 'auto::晴天::周杰伦', title: '晴天', artist: '周杰伦', album: '叶惠美', cover: '', songId: '', source: '' },
    { key: 'auto::泡沫::邓紫棋', title: '泡沫', artist: '邓紫棋', album: 'Xposed', cover: '', songId: '', source: '' },
    { key: 'auto::十年::陈奕迅', title: '十年', artist: '陈奕迅', album: '黑·白·灰', cover: '', songId: '', source: '' },
  ];

  function renderHomeShelf() {
    const shelf = document.getElementById('homeMusicShelf');
    if (!shelf) return;
    const snap = store.getSnapshot();
    const combined = [];
    const seen = new Set();
    for (const t of [...snap.history, ...snap.likes, ...DEFAULT_HOME_PICKS]) {
      if (!t || !t.title || seen.has(t.key)) continue;
      seen.add(t.key);
      combined.push(t);
      if (combined.length >= 3) break;
    }
    const subLabel = snap.history.length
      ? `最近播放 ${snap.history.length} 首 · 喜欢 ${snap.likes.length} 首`
      : snap.likes.length
        ? `已喜欢 ${snap.likes.length} 首`
        : '点一下直接试听，听过的歌会自动收录到这里';

    shelf.innerHTML = `
      <div class="home-music-shelf__head">
        <h4>我的音乐 <small>${esc(subLabel)}</small></h4>
        <div class="home-music-shelf__acts">
          <button type="button" data-shelf-open="likes">♥ 喜欢</button>
          <button type="button" data-shelf-open="playlists">歌单</button>
          <button type="button" data-shelf-immersive>黑胶沉浸页</button>
        </div>
      </div>
      <div class="home-music-shelf__grid">
        ${combined.map((t, i) => `
          <button type="button" class="home-music-chip" data-shelf-play="${i}" title="播放《${esc(t.title)}》">
            <span class="home-music-chip__play">▶</span>
            <span class="home-music-chip__meta">
              <b>${esc(t.title)}</b>
              <small>${esc([t.artist, t.album].filter(Boolean).join(' · ') || '点击试听')}</small>
            </span>
          </button>`).join('')}
      </div>
    `;
    shelf.querySelectorAll('[data-shelf-play]').forEach(btn => {
      btn.addEventListener('click', () => {
        window.WorkbenchPlayer?.playQueue?.(combined, Number(btn.dataset.shelfPlay));
      });
    });
    shelf.querySelectorAll('[data-shelf-open]').forEach(btn => {
      btn.addEventListener('click', () => openDrawer(btn.dataset.shelfOpen));
    });
    shelf.querySelector('[data-shelf-immersive]')?.addEventListener('click', () => {
      window.WorkbenchImmersive?.open?.();
    });
  }

  function boot() {
    buildDrawer();
    store.subscribe(() => {
      syncLikeButtons();
      renderHomeShelf();
      if (drawerEl && !drawerEl.hidden) renderDrawer();
    });
    const mp = window.WorkbenchPlayer;
    if (mp) {
      mp.on('statechange', syncLikeButtons);
      mp.on('playstarted', ({ track }) => {
        if (track && !track.localUrl) store.recordHistory(track);
      });
    }
    const likeBtn = document.getElementById('mpLikeBtn');
    if (likeBtn && !likeBtn.dataset.libBound) {
      likeBtn.dataset.libBound = '1';
      likeBtn.addEventListener('click', toggleLikeCurrent);
    }
    const libBtn = document.getElementById('mpLibBtn');
    if (libBtn && !libBtn.dataset.libBound) {
      libBtn.dataset.libBound = '1';
      libBtn.addEventListener('click', () => toggleDrawer());
    }
    syncLikeButtons();
    renderHomeShelf();
    // 兼容 studio-glass.js 异步构建 #homeMusicShelf
    if (!document.getElementById('homeMusicShelf')) {
      setTimeout(renderHomeShelf, 350);
    }
  }

  root.WorkbenchLibrary = {
    store,
    createLibraryStore,
    openDrawer,
    closeDrawer,
    toggleDrawer,
    toggleLikeCurrent,
    isLiked: key => store.isLiked(key),
    getSnapshot: () => store.getSnapshot(),
  };

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', boot);
  } else {
    boot();
  }
})(typeof window !== 'undefined' ? window : globalThis);
