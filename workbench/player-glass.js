/* ==========================================================================
   拾音工坊 · 独立网页音乐播放器脚本（完全解耦，零侵入现有制作/设计流程）
   能力：
   1. 顶层全局底部悬浮播放条（进设计台 iframe 持续播放不断音）与迷你黑胶胶囊；
   2. 歌曲列表（.artist-track）自动挂载 ▶ 试听按钮，一键播放或加入队列；
   3. 支持本地音频多文件导入秒播（MP3/FLAC/WAV/M4A/OGG）+ 后端 LX 自定义源解析；
   4. 支持 LRC 同步歌词滚动、播放队列抽屉、顺序/单曲/随机切换与音源管理弹窗。
   ========================================================================== */
(() => {
  'use strict';

  const audio = new Audio();
  audio.preload = 'metadata';
  audio.crossOrigin = 'anonymous';
  const listeners = new Map();
  function on(event, fn) {
    if (!listeners.has(event)) listeners.set(event, new Set());
    listeners.get(event).add(fn);
    return () => listeners.get(event)?.delete(fn);
  }
  function emit(event, detail) {
    const set = listeners.get(event);
    if (!set) return;
    set.forEach(fn => { try { fn(detail); } catch (_) {} });
  }

  const PREFS_KEY = 'fold-music-player-prefs-v1';

  const state = {
    queue: [],
    currentIndex: -1,
    playMode: 'list', // list | single | shuffle
    volume: 0.85,
    muted: false,
    collapsed: true,
    activePopover: null, // null | 'lyrics' | 'queue'
    lyrics: [], // [{ time, text, trans }]
    activeLyricIdx: -1,
    sources: [],
    resolving: false,
    localObjectUrls: new Set(),
  };

  let dockEl, miniPillEl, lyricsPopEl, queuePopEl, modalEl, localFileInput, lxFileInput;
  let toastTimer = null;
  let stageObserver = null;
  let popoverObserver = null;
  let decorateScheduled = false;
  let popoverScheduled = false;
  let lastCoverKey = null;
  let playSeq = 0;
  let resolveAbort = null;
  let lyricsAbort = null;
  let isSeeking = false;

  /**
   * 仅允许安全的 http(s) 或同源单斜杠相对路径，阻断 javascript:/data:/协议相对地址。
   */
  function safeUrl(raw) {
    const s = String(raw || '').trim();
    if (!s) return '';
    if (/^https?:\/\//i.test(s)) return s;
    if (s.startsWith('/') && !s.startsWith('//')) return s;
    return '';
  }

  function renderCoverEl(container, url) {
    if (!container) return;
    container.textContent = '';
    const clean = safeUrl(url);
    if (!clean) {
      container.textContent = '♪';
      return;
    }
    const img = document.createElement('img');
    img.src = clean;
    img.alt = '';
    img.addEventListener('error', () => {
      img.remove();
      if (!container.childNodes.length) container.textContent = '♪';
    });
    container.appendChild(img);
  }

  function revokeLocalTrack(track) {
    if (track?.localUrl && state.localObjectUrls.has(track.localUrl)) {
      try { URL.revokeObjectURL(track.localUrl); } catch (_) {}
      state.localObjectUrls.delete(track.localUrl);
    }
  }

  function clearAudioAndLyrics() {
    if (resolveAbort) { try { resolveAbort.abort(); } catch (_) {} resolveAbort = null; }
    if (lyricsAbort) { try { lyricsAbort.abort(); } catch (_) {} lyricsAbort = null; }
    state.resolving = false;
    audio.pause();
    audio.removeAttribute('src');
    try { audio.load(); } catch (_) {}
    state.lyrics = [];
    state.activeLyricIdx = -1;
    renderLyrics();
  }

  function loadPrefs() {
    try {
      const raw = localStorage.getItem(PREFS_KEY);
      if (!raw) return;
      const saved = JSON.parse(raw);
      if (!saved || typeof saved !== 'object') return;
      if (['list', 'single', 'shuffle'].includes(saved.playMode)) state.playMode = saved.playMode;
      if (Number.isFinite(saved.volume) && saved.volume >= 0 && saved.volume <= 1) state.volume = saved.volume;
      if (typeof saved.muted === 'boolean') state.muted = saved.muted;
      if (Array.isArray(saved.queue)) {
        state.queue = saved.queue
          .filter(t => t && typeof t === 'object' && typeof t.title === 'string' && t.title.trim() && !t.localUrl)
          .slice(0, 80)
          .map(t => {
            const title = t.title.trim().slice(0, 200);
            const artist = typeof t.artist === 'string' ? t.artist.trim().slice(0, 200) : '';
            const album = typeof t.album === 'string' ? t.album.trim().slice(0, 200) : '';
            const songId = typeof t.songId === 'string' ? t.songId.trim().slice(0, 120) : '';
            const source = typeof t.source === 'string' ? t.source.trim().slice(0, 40) : '';
            const key = typeof t.key === 'string' && t.key.trim()
              ? t.key.trim().slice(0, 300)
              : `${source || 'auto'}::${songId || (title + '::' + artist)}`;
            return { key, title, artist, album, cover: safeUrl(t.cover), songId, source };
          });
        const idx = Number(saved.currentIndex);
        if (Number.isInteger(idx) && idx >= 0 && idx < state.queue.length) {
          state.currentIndex = idx;
        } else if (state.queue.length) {
          state.currentIndex = 0;
        }
      }
    } catch (_) {}
  }

  function savePrefs() {
    try {
      const onlineQueue = [];
      let mappedIdx = -1;
      state.queue.forEach((t, i) => {
        if (!t || t.localUrl) return;
        if (onlineQueue.length >= 80) return;
        if (i === state.currentIndex) mappedIdx = onlineQueue.length;
        onlineQueue.push({
          key: t.key,
          title: t.title,
          artist: t.artist || '',
          album: t.album || '',
          cover: t.cover || '',
          songId: t.songId || '',
          source: t.source || '',
        });
      });
      localStorage.setItem(PREFS_KEY, JSON.stringify({
        playMode: state.playMode,
        volume: state.volume,
        muted: state.muted,
        queue: onlineQueue,
        currentIndex: mappedIdx,
      }));
    } catch (_) {}
  }

  function escHtml(s) {
    return String(s ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function fmtTime(sec) {
    if (!Number.isFinite(sec) || sec < 0) return '00:00';
    const m = Math.floor(sec / 60);
    const s = Math.floor(sec % 60);
    return `${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`;
  }

  function showToast(msg, duration = 2600) {
    let el = document.getElementById('mpToast');
    if (!el) {
      el = document.createElement('div');
      el.id = 'mpToast';
      el.className = 'mp-toast';
      document.body.appendChild(el);
    }
    el.textContent = msg;
    el.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { el.hidden = true; }, duration);
  }

  function parseLrc(lrcText, tlyricText) {
    const map = new Map();
    const parseLines = (raw, isTrans) => {
      if (!raw) return;
      for (const line of String(raw).split(/\r?\n/)) {
        const matches = [...line.matchAll(/\[(\d{1,3}):(\d{2})(?:\.(\d{1,3}))?\]/g)];
        if (!matches.length) continue;
        const text = line.replace(/\[[^\]]+\]/g, '').trim();
        if (!text) continue;
        for (const m of matches) {
          const min = Number(m[1]);
          const sec = Number(m[2]);
          const ms = m[3] ? Number(m[3].padEnd(3, '0')) / 1000 : 0;
          const time = Math.round((min * 60 + sec + ms) * 100) / 100;
          const prev = map.get(time) || { time, text: '', trans: '' };
          if (isTrans) prev.trans = text;
          else prev.text = text;
          map.set(time, prev);
        }
      }
    };
    parseLines(lrcText, false);
    parseLines(tlyricText, true);
    return [...map.values()].filter(x => x.text).sort((a, b) => a.time - b.time);
  }

  async function refreshSources() {
    try {
      const res = await fetch('/api/player/sources');
      if (!res.ok) return;
      const data = await res.json();
      state.sources = Array.isArray(data.sources) ? data.sources : [];
      const topBtn = document.getElementById('btnMusicSources');
      if (topBtn) {
        topBtn.classList.add('has-source');
      }
      renderSourceList();
    } catch (_) {}
  }

  async function fetchLyricsFor(track, seq) {
    if (lyricsAbort) { try { lyricsAbort.abort(); } catch (_) {} lyricsAbort = null; }
    state.lyrics = [];
    state.activeLyricIdx = -1;
    renderLyrics();
    if (!track || track.localUrl) return;
    const ctrl = new AbortController();
    lyricsAbort = ctrl;
    try {
      const qs = new URLSearchParams({
        title: track.title || '',
        artist: track.artist || '',
        source: track.source || '',
        songId: String(track.songId || ''),
      });
      const res = await fetch('/api/player/lyrics?' + qs.toString(), { signal: ctrl.signal });
      if (!res.ok || seq !== playSeq) return;
      const data = await res.json();
      if (seq !== playSeq || currentTrack()?.key !== track.key) return;
      state.lyrics = parseLrc(data.lrc || '', data.tlyric || '');
      renderLyrics();
      emit('lyricschange', { track, lyrics: state.lyrics });
    } catch (_) {} finally {
      if (lyricsAbort === ctrl) lyricsAbort = null;
    }
  }

  function currentTrack() {
    return state.currentIndex >= 0 ? state.queue[state.currentIndex] || null : null;
  }

  function syncDockUI() {
    if (!dockEl || !miniPillEl) return;
    const t = currentTrack();
    const isPlaying = !audio.paused && !audio.ended;

    dockEl.classList.toggle('is-collapsed', state.collapsed);
    document.body.classList.toggle('mp-dock-open', !state.collapsed);
    miniPillEl.hidden = !state.collapsed;
    miniPillEl.classList.toggle('is-playing', isPlaying);

    const muteBtn = dockEl.querySelector('#mpMuteBtn');
    if (muteBtn) {
      const isMuted = audio.muted || audio.volume === 0;
      const icon = isMuted ? '🔇' : '🔊';
      if (muteBtn.textContent !== icon) muteBtn.textContent = icon;
      muteBtn.title = isMuted ? '取消静音' : '静音';
    }

    const coverKey = safeUrl(t?.cover || '');
    if (coverKey !== lastCoverKey) {
      lastCoverKey = coverKey;
      renderCoverEl(dockEl.querySelector('#mpCover'), coverKey);
      renderCoverEl(miniPillEl.querySelector('#mpMiniDisc'), coverKey);
    }
    dockEl.querySelector('#mpTitle').textContent = t ? t.title : '拾音播放器';
    dockEl.querySelector('#mpSub').textContent = state.resolving
      ? '正在解析播放音源…'
      : t
        ? [t.artist, t.providerLabel || t.album].filter(Boolean).join(' · ')
        : '点歌曲 ▶ 试听，或导入本地音乐 / LX 音源';
    dockEl.querySelector('#mpPlayBtn').textContent = state.resolving ? '…' : isPlaying ? '❚❚' : '▶';

    const modeLabels = { list: '循环', single: '单曲', shuffle: '随机' };
    dockEl.querySelector('#mpModeBtn').textContent = modeLabels[state.playMode] || '循环';
    dockEl.querySelector('#mpLyricsBtn').classList.toggle('is-active', state.activePopover === 'lyrics');
    dockEl.querySelector('#mpQueueBtn').classList.toggle('is-active', state.activePopover === 'queue');

    miniPillEl.querySelector('#mpMiniText').textContent = t
      ? `${isPlaying ? '♪ ' : ''}${t.title}`
      : '音乐播放器';

    // 同步列表中正在播放的歌曲行状态（仅在文本真正变化时写入 textContent，避免无意义 DOM mutation）
    document.querySelectorAll('.mp-row-play, .mp-suggest-play').forEach(btn => {
      const same = Boolean(t && btn.dataset.mpKey === t.key && isPlaying);
      btn.classList.toggle('is-playing', same);
      const nextLabel = same ? '❚❚' : '▶';
      if (btn.textContent !== nextLabel) btn.textContent = nextLabel;
    });
    document.querySelectorAll('.mp-maker-play').forEach(btn => {
      const same = Boolean(t && btn.dataset.mpKey === t.key && isPlaying);
      btn.classList.toggle('is-playing', same);
      const nextLabel = same ? '❚❚ 暂停试听' : '▶ 试听原曲';
      if (btn.textContent !== nextLabel) btn.textContent = nextLabel;
    });

    if ('mediaSession' in navigator && t) {
      try {
        navigator.mediaSession.metadata = new MediaMetadata({
          title: t.title || '未知歌曲',
          artist: t.artist || '',
          album: t.album || '',
          artwork: t.cover ? [{ src: t.cover }] : [],
        });
      } catch (_) {}
    }
    emit('statechange', {
      track: t,
      isPlaying,
      resolving: state.resolving,
      playMode: state.playMode,
      collapsed: state.collapsed,
      muted: audio.muted,
      volume: audio.volume,
      queueLength: state.queue.length,
      currentIndex: state.currentIndex,
    });
  }

  function renderLyrics() {
    if (!lyricsPopEl) return;
    const body = lyricsPopEl.querySelector('.mp-popover__body');
    if (!state.lyrics.length) {
      body.innerHTML = '<div class="mp-lyric-line">暂无同步歌词</div>';
      return;
    }
    body.innerHTML = state.lyrics
      .map((l, i) => `<div class="mp-lyric-line${i === state.activeLyricIdx ? ' is-active' : ''}" data-idx="${i}">${escHtml(l.text)}${l.trans ? `<small>${escHtml(l.trans)}</small>` : ''}</div>`)
      .join('');
    body.querySelectorAll('.mp-lyric-line[data-idx]').forEach(el => {
      el.addEventListener('click', () => {
        const line = state.lyrics[Number(el.dataset.idx)];
        if (line && Number.isFinite(line.time)) audio.currentTime = line.time;
      });
    });
  }

  function updateActiveLyric(nowSec) {
    if (!state.lyrics.length) return;
    let idx = -1;
    for (let i = 0; i < state.lyrics.length; i++) {
      if (state.lyrics[i].time <= nowSec + 0.15) idx = i;
      else break;
    }
    if (idx !== state.activeLyricIdx) {
      state.activeLyricIdx = idx;
      emit('lyricindex', { index: idx, line: state.lyrics[idx] || null });
      if (lyricsPopEl && !lyricsPopEl.hidden) {
        lyricsPopEl.querySelectorAll('.mp-lyric-line').forEach((el, i) => {
          el.classList.toggle('is-active', i === idx);
          if (i === idx) el.scrollIntoView({ block: 'center', behavior: 'smooth' });
        });
      }
    }
  }

  function renderQueue() {
    if (!queuePopEl) return;
    const body = queuePopEl.querySelector('.mp-popover__body');
    if (!state.queue.length) {
      body.innerHTML = '<div class="mp-lyric-line">播放队列为空，去搜歌点 ▶ 或导入本地音乐</div>';
      return;
    }
    body.innerHTML = state.queue
      .map((t, i) => `<div class="mp-q-item${i === state.currentIndex ? ' is-current' : ''}" data-idx="${i}">
        <div class="mp-q-item__info"><b>${escHtml(t.title)}</b><small>${escHtml([t.artist, t.localUrl ? '本地音频' : t.album].filter(Boolean).join(' · '))}</small></div>
        <button type="button" class="mp-icon-btn" data-rm="${i}" title="移除">×</button>
      </div>`)
      .join('');
    body.querySelectorAll('.mp-q-item').forEach(el => {
      el.addEventListener('click', e => {
        if (e.target.closest('[data-rm]')) return;
        playIndex(Number(el.dataset.idx));
      });
    });
    body.querySelectorAll('[data-rm]').forEach(btn => {
      btn.addEventListener('click', e => {
        e.stopPropagation();
        const idx = Number(btn.dataset.rm);
        const [removed] = state.queue.splice(idx, 1);
        revokeLocalTrack(removed);
        if (idx < state.currentIndex) state.currentIndex--;
        else if (idx === state.currentIndex) {
          ++playSeq;
          clearAudioAndLyrics();
          state.currentIndex = Math.min(state.currentIndex, state.queue.length - 1);
        }
        renderQueue();
        savePrefs();
        syncDockUI();
      });
    });
  }

  async function playIndex(index) {
    if (index < 0 || index >= state.queue.length) return;
    const seq = ++playSeq;
    clearAudioAndLyrics();
    state.currentIndex = index;
    state.collapsed = false;
    const track = state.queue[index];
    savePrefs();
    renderQueue();
    syncDockUI();

    // 1. 本地音频直接秒播
    if (track.localUrl) {
      track.providerLabel = '本地音频';
      audio.src = track.localUrl;
      emit('trackchange', { track, index });
      try {
        await audio.play();
        emit('playstarted', { track });
      } catch (err) {
        if (seq !== playSeq || err?.name === 'AbortError') return;
        showToast('浏览器拦截了自动播放，请再点一次播放键');
      }
      if (seq === playSeq) syncDockUI();
      return;
    }

    // 2. 在线歌曲通过后端 /api/player/resolve 解析（优先 LX 源，自动回退内置公开音轨）
    state.resolving = true;
    syncDockUI();
    const ctrl = new AbortController();
    resolveAbort = ctrl;
    try {
      const res = await fetch('/api/player/resolve', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        signal: ctrl.signal,
        body: JSON.stringify({
          title: track.title,
          artist: track.artist,
          album: track.album || '',
          source: track.source || '',
          songId: String(track.songId || ''),
          quality: '320k',
        }),
      });
      if (seq !== playSeq) return;
      const data = await res.json();
      if (seq !== playSeq) return;
      state.resolving = false;
      const candidateUrl = safeUrl(data.streamUrl || data.url || '');
      if (!res.ok || !data.ok || !candidateUrl) {
        showToast(data.error || '未解析到可播音源，请点右上角「音源」导入 LX 脚本或本地音乐', 4200);
        syncDockUI();
        return;
      }
      track.providerLabel = data.provider ? `音源: ${data.provider}` : '在线播放';
      audio.src = candidateUrl;
      emit('trackchange', { track, index });
      fetchLyricsFor(track, seq);
      try {
        await audio.play();
        emit('playstarted', { track });
      } catch (playErr) {
        if (seq !== playSeq || playErr?.name === 'AbortError') return;
        showToast('浏览器拦截了自动播放，请再点一次播放键');
      }
      if (seq === playSeq) syncDockUI();
    } catch (err) {
      if (seq !== playSeq || err?.name === 'AbortError') return;
      state.resolving = false;
      showToast('播放解析失败：' + (err.message || err), 3500);
      syncDockUI();
    } finally {
      if (resolveAbort === ctrl) resolveAbort = null;
    }
  }

  function playTrack(track) {
    const existing = state.queue.findIndex(x => x.key === track.key);
    if (existing >= 0) {
      if (existing === state.currentIndex && !audio.paused) {
        audio.pause();
        syncDockUI();
        return;
      }
      playIndex(existing);
      return;
    }
    state.queue.push(track);
    playIndex(state.queue.length - 1);
  }

  function playQueue(tracks, startIndex = 0) {
    const list = (Array.isArray(tracks) ? tracks : []).filter(t => t && t.title);
    if (!list.length) return;
    const idx = Math.max(0, Math.min(startIndex, list.length - 1));
    const target = list[idx];
    const cur = currentTrack();
    if (cur && cur.key === target.key) {
      if (!audio.paused) {
        audio.pause();
        syncDockUI();
        return;
      }
      if (audio.src) {
        audio.play().catch(() => {});
        syncDockUI();
        return;
      }
    }
    state.queue = list.map(t => ({ ...t }));
    playIndex(idx);
  }

  function playNext(step = 1, { auto = false } = {}) {
    if (!state.queue.length) return;
    if (auto && state.playMode === 'single' && step === 1 && audio.src) {
      audio.currentTime = 0;
      audio.play().catch(() => {});
      return;
    }
    if (state.playMode === 'shuffle' && state.queue.length > 1) {
      let next = state.currentIndex;
      while (next === state.currentIndex) next = Math.floor(Math.random() * state.queue.length);
      playIndex(next);
      return;
    }
    const base = state.currentIndex >= 0 ? state.currentIndex : 0;
    const next = (base + step + state.queue.length) % state.queue.length;
    playIndex(next);
  }

  function handleLocalAudioFiles(fileList) {
    const files = Array.from(fileList || []).filter(f => f && f.size > 0);
    if (!files.length) return;
    let firstIdx = -1;
    for (const f of files) {
      const objUrl = URL.createObjectURL(f);
      state.localObjectUrls.add(objUrl);
      const cleanName = f.name.replace(/\.[^.]+$/, '');
      const parts = cleanName.split(/\s*-\s*/);
      const artist = parts.length >= 2 ? parts[0].trim() : '本地音乐';
      const title = parts.length >= 2 ? parts.slice(1).join(' - ').trim() : cleanName;
      const track = {
        key: `local::${f.name}::${f.size}`,
        title,
        artist,
        album: '本地文件',
        cover: '',
        localUrl: objUrl,
      };
      state.queue.push(track);
      if (firstIdx < 0) firstIdx = state.queue.length - 1;
    }
    showToast(`已导入 ${files.length} 首本地音频`);
    if (firstIdx >= 0) playIndex(firstIdx);
    closeModal();
  }

  function renderSourceList() {
    if (!modalEl) return;
    const listEl = modalEl.querySelector('#mpSourceList');
    if (!listEl) return;
    if (!state.sources.length) {
      listEl.innerHTML = '<div style="font-size:12px;color:var(--mp-ink-2);padding:6px 0">尚未导入任何 LX 自定义源脚本。可导入本地音频直接听歌，或在下方导入你的 LX .js 脚本。</div>';
      return;
    }
    listEl.innerHTML = state.sources
      .map(s => {
        const platNames = Array.isArray(s.platforms)
          ? s.platforms.map(p => (typeof p === 'string' ? p : (p?.name || p?.id || ''))).filter(Boolean)
          : [];
        const plats = platNames.length ? `支持平台：${platNames.join(', ')}` : '';
        const errInfo = s.error ? `错误：${s.error}` : plats;
        return `<div class="mp-src-item">
          <div class="mp-src-item__meta">
            <b>${escHtml(s.name || s.id)} ${s.version ? `<span class="mp-badge">v${escHtml(s.version)}</span>` : ''}<span class="mp-badge${s.status === 'ok' ? '' : ' is-err'}">${s.status === 'ok' ? 'OK' : '异常'}</span></b>
            <small>${escHtml(errInfo || s.description || '已加载')}</small>
          </div>
          <div class="mp-btn-row">
            <button type="button" class="mp-pill-btn${s.enabled ? ' is-active' : ''}" data-toggle-src="${escHtml(s.id)}" data-enabled="${s.enabled ? '1' : '0'}">${s.enabled ? '已启用' : '已停用'}</button>
            <button type="button" class="mp-pill-btn" data-del-src="${escHtml(s.id)}">删除</button>
          </div>
        </div>`;
      })
      .join('');

    listEl.querySelectorAll('[data-toggle-src]').forEach(btn => {
      btn.addEventListener('click', async () => {
        const id = btn.dataset.toggleSrc;
        const nextEnabled = btn.dataset.enabled !== '1';
        await fetch('/api/player/sources/toggle', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ id, enabled: nextEnabled }),
        });
        refreshSources();
      });
    });
    listEl.querySelectorAll('[data-del-src]').forEach(btn => {
      btn.addEventListener('click', async () => {
        const id = btn.dataset.delSrc;
        await fetch('/api/player/sources/' + encodeURIComponent(id), { method: 'DELETE' });
        showToast('已删除音源脚本');
        refreshSources();
      });
    });
  }

  async function importLxScript(filename, code) {
    if (!code || !code.trim()) {
      showToast('请先选择或粘贴 LX `.js` 脚本内容');
      return;
    }
    const statusEl = modalEl?.querySelector('#mpImportStatus');
    if (statusEl) statusEl.textContent = '正在沙箱校验 LX 脚本…';
    try {
      const res = await fetch('/api/player/sources/import', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ filename, code }),
      });
      const data = await res.json();
      if (!res.ok || !data.ok) {
        if (statusEl) statusEl.textContent = data.error || '导入失败';
        showToast(data.error || 'LX 脚本校验失败', 4000);
        return;
      }
      if (statusEl) statusEl.textContent = `导入成功：${data.source?.name || filename}`;
      const ta = modalEl?.querySelector('#mpLxCodeInput');
      if (ta) ta.value = '';
      showToast(`已导入并启用音源：${data.source?.name || filename}`);
      refreshSources();
    } catch (err) {
      if (statusEl) statusEl.textContent = '请求失败：' + err.message;
    }
  }

  function openModal() {
    if (!modalEl) return;
    modalEl.hidden = false;
    refreshSources();
  }
  function closeModal() {
    if (modalEl) modalEl.hidden = true;
  }

  function togglePopover(kind) {
    state.activePopover = state.activePopover === kind ? null : kind;
    lyricsPopEl.hidden = state.activePopover !== 'lyrics';
    queuePopEl.hidden = state.activePopover !== 'queue';
    if (state.activePopover === 'lyrics') renderLyrics();
    if (state.activePopover === 'queue') renderQueue();
    syncDockUI();
  }

  function buildUI() {
    // 1. 顶栏挂载「音源」入口
    const acts = document.querySelector('.bar .acts');
    if (acts && !document.getElementById('btnMusicSources')) {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.id = 'btnMusicSources';
      btn.className = 'btn';
      btn.title = '打开音乐播放器与音源设置';
      btn.innerHTML = '<i class="mp-dot"></i><span>听歌 / 音源</span>';
      btn.addEventListener('click', () => {
        state.collapsed = false;
        syncDockUI();
        openModal();
      });
      const themeBtn = document.getElementById('btnTheme');
      if (themeBtn) acts.insertBefore(btn, themeBtn);
      else acts.appendChild(btn);
    }

    // 2. 隐藏文件选择器
    localFileInput = document.createElement('input');
    localFileInput.type = 'file';
    localFileInput.accept = 'audio/*,.mp3,.flac,.wav,.m4a,.ogg,.aac';
    localFileInput.multiple = true;
    localFileInput.hidden = true;
    localFileInput.addEventListener('change', () => {
      handleLocalAudioFiles(localFileInput.files);
      localFileInput.value = '';
    });

    lxFileInput = document.createElement('input');
    lxFileInput.type = 'file';
    lxFileInput.accept = '.js,text/javascript,application/javascript';
    lxFileInput.hidden = true;
    lxFileInput.addEventListener('change', async () => {
      const f = lxFileInput.files?.[0];
      if (!f) return;
      const text = await f.text();
      await importLxScript(f.name, text);
      lxFileInput.value = '';
    });
    document.body.append(localFileInput, lxFileInput);

    // 3. 底部悬浮播放条
    dockEl = document.createElement('div');
    dockEl.id = 'mpDock';
    dockEl.className = 'mp-dock is-collapsed';
    dockEl.setAttribute('role', 'region');
    dockEl.setAttribute('aria-label', '拾音音乐播放器');
    dockEl.innerHTML = `
      <div class="mp-track" id="mpTrackTrigger" title="点击展开全屏沉浸播放页" style="cursor:pointer">
        <div class="mp-cover" id="mpCover">♪</div>
        <div class="mp-meta">
          <div class="mp-title" id="mpTitle">拾音播放器</div>
          <div class="mp-sub" id="mpSub">点歌曲 ▶ 试听，或导入本地音乐 / LX 音源</div>
        </div>
      </div>
      <div class="mp-center">
        <div class="mp-controls">
          <button type="button" class="mp-icon-btn" id="mpModeBtn" title="切换播放模式">循环</button>
          <button type="button" class="mp-icon-btn" id="mpPrevBtn" title="上一首">⏮</button>
          <button type="button" class="mp-play-btn" id="mpPlayBtn" title="播放 / 暂停">▶</button>
          <button type="button" class="mp-icon-btn" id="mpNextBtn" title="下一首">⏭</button>
          <button type="button" class="mp-icon-btn" id="mpLocalQuickBtn" title="导入本地音频">＋</button>
        </div>
        <div class="mp-progress-row">
          <span id="mpCurTime">00:00</span>
          <input type="range" class="mp-seek" id="mpSeek" min="0" max="1000" value="0" aria-label="播放进度">
          <span id="mpDurTime">00:00</span>
        </div>
      </div>
      <div class="mp-right">
        <button type="button" class="mp-icon-btn" id="mpLikeBtn" title="收藏到我喜欢的音乐">♡</button>
        <button type="button" class="mp-icon-btn" id="mpMuteBtn" title="静音">🔊</button>
        <input type="range" class="mp-vol" id="mpVol" min="0" max="1" step="0.02" value="0.85" aria-label="音量">
        <button type="button" class="mp-pill-btn" id="mpFxBtn" title="实时频谱、10段EQ均衡器与倍速">音效</button>
        <button type="button" class="mp-pill-btn" id="mpLibBtn" title="我喜欢的音乐、自建歌单与播放历史">歌单</button>
        <button type="button" class="mp-pill-btn" id="mpLyricsBtn">词</button>
        <button type="button" class="mp-pill-btn" id="mpQueueBtn">队列</button>
        <button type="button" class="mp-icon-btn" id="mpCollapseBtn" title="收起为迷你胶囊">▾</button>
      </div>
    `;

    // 4. 收起后的右下角迷你胶囊
    miniPillEl = document.createElement('button');
    miniPillEl.type = 'button';
    miniPillEl.id = 'mpMiniPill';
    miniPillEl.className = 'mp-mini-pill';
    miniPillEl.title = '展开拾音音乐播放器';
    miniPillEl.innerHTML = `<span class="mp-mini-disc" id="mpMiniDisc">♪</span><span class="mp-mini-text" id="mpMiniText">音乐播放器</span>`;
    miniPillEl.addEventListener('click', () => {
      state.collapsed = false;
      syncDockUI();
    });

    // 5. 歌词浮窗 & 队列浮窗
    lyricsPopEl = document.createElement('div');
    lyricsPopEl.id = 'mpLyricsPopover';
    lyricsPopEl.className = 'mp-popover';
    lyricsPopEl.hidden = true;
    lyricsPopEl.innerHTML = `<div class="mp-popover__head"><span>同步歌词</span><div class="mp-btn-row"><button type="button" class="mp-pill-btn" id="mpPipLyricsBtn" title="打开桌面置顶悬浮歌词小窗">桌面词</button><button type="button" class="mp-icon-btn" id="mpCloseLyrics">×</button></div></div><div class="mp-popover__body"></div>`;

    queuePopEl = document.createElement('div');
    queuePopEl.id = 'mpQueuePopover';
    queuePopEl.className = 'mp-popover';
    queuePopEl.hidden = true;
    queuePopEl.innerHTML = `<div class="mp-popover__head"><span>播放队列</span><div class="mp-btn-row"><button type="button" class="mp-pill-btn" id="mpClearQueue">清空</button><button type="button" class="mp-icon-btn" id="mpCloseQueue">×</button></div></div><div class="mp-popover__body"></div>`;

    // 6. 音源管理弹窗
    modalEl = document.createElement('div');
    modalEl.id = 'mpSourceModal';
    modalEl.className = 'mp-modal';
    modalEl.hidden = true;
    modalEl.innerHTML = `
      <div class="mp-modal__card" role="dialog" aria-modal="true" aria-label="音乐播放器与音源设置">
        <div class="mp-modal__head">
          <h3>拾音音乐播放器 · 音源管理</h3>
          <button type="button" class="mp-icon-btn" id="mpCloseModal">×</button>
        </div>
        <div class="mp-modal__body">
          <div class="mp-section">
            <h4>1. 内置开箱直连（已自动启用）</h4>
            <p>已默认开启内置 Bilibili 公开音轨回退通道（与拾光音乐内置通道同类机制）：现在直接去搜歌手或歌曲，点每首歌旁的「▶」无需任何配置即可直接整首播放、拖动进度条并同步歌词。</p>
          </div>
          <div class="mp-section">
            <h4>2. 本地音频直接播放</h4>
            <p>支持导入电脑本地 MP3 / FLAC / WAV / M4A / OGG 文件，无需上传、零延迟秒播，切到设计页持续播放不断音。</p>
            <div class="mp-btn-row">
              <button type="button" class="mp-btn mp-btn--primary" id="mpPickLocalBtn">选择本地音乐文件</button>
            </div>
          </div>
          <div class="mp-section">
            <h4>3. LX 自定义源（.js 脚本 · 可选高优先级）</h4>
            <p>如你有自己的标准 LX 协议 .js 脚本可在此导入，导入后优先走 LX 源，未命中时自动回退到内置公开音轨。</p>
            <div class="mp-btn-row" style="margin-bottom:10px">
              <button type="button" class="mp-btn mp-btn--primary" id="mpPickLxBtn">选择本地 .js 脚本导入</button>
              <span id="mpImportStatus" style="font-size:12px;color:var(--mp-ink-2)"></span>
            </div>
            <div class="mp-url-row">
              <input type="url" id="mpLxUrlInput" class="mp-url-input" placeholder="或粘贴远程 LX .js 脚本链接（https://...）">
              <button type="button" class="mp-btn" id="mpImportLxUrlBtn">从链接导入</button>
            </div>
            <textarea id="mpLxCodeInput" class="mp-textarea" placeholder="或直接在此粘贴 LX 自定义源 .js 脚本源码…"></textarea>
            <div class="mp-btn-row">
              <button type="button" class="mp-btn" id="mpPasteLxBtn">校验并导入粘贴的脚本</button>
            </div>
            <div class="mp-src-list" id="mpSourceList"></div>
          </div>
        </div>
      </div>
    `;

    document.body.append(dockEl, miniPillEl, lyricsPopEl, queuePopEl, modalEl);

    // 绑定控制事件
    dockEl.querySelector('#mpTrackTrigger')?.addEventListener('click', () => {
      emit('openimmersive', { track: currentTrack() });
    });
    dockEl.querySelector('#mpPlayBtn').addEventListener('click', () => {
      if (!currentTrack()) {
        if (state.queue.length) playIndex(0);
        else openModal();
        return;
      }
      if (!audio.src) {
        playIndex(state.currentIndex);
        return;
      }
      if (audio.paused) audio.play().catch(() => {});
      else audio.pause();
      syncDockUI();
    });
    dockEl.querySelector('#mpPrevBtn').addEventListener('click', () => playNext(-1));
    dockEl.querySelector('#mpNextBtn').addEventListener('click', () => playNext(1));
    dockEl.querySelector('#mpModeBtn').addEventListener('click', () => {
      const order = ['list', 'single', 'shuffle'];
      state.playMode = order[(order.indexOf(state.playMode) + 1) % order.length];
      savePrefs();
      syncDockUI();
    });
    dockEl.querySelector('#mpLocalQuickBtn').addEventListener('click', () => localFileInput.click());
    dockEl.querySelector('#mpLyricsBtn').addEventListener('click', () => togglePopover('lyrics'));
    dockEl.querySelector('#mpQueueBtn').addEventListener('click', () => togglePopover('queue'));
    dockEl.querySelector('#mpSrcBtn')?.addEventListener('click', openModal);
    dockEl.querySelector('#mpCollapseBtn').addEventListener('click', () => {
      state.collapsed = true;
      state.activePopover = null;
      lyricsPopEl.hidden = true;
      queuePopEl.hidden = true;
      syncDockUI();
    });

    const seekEl = dockEl.querySelector('#mpSeek');
    seekEl.addEventListener('pointerdown', () => { isSeeking = true; });
    const endSeek = () => { isSeeking = false; };
    seekEl.addEventListener('pointerup', endSeek);
    seekEl.addEventListener('pointercancel', endSeek);
    seekEl.addEventListener('input', () => {
      if (Number.isFinite(audio.duration) && audio.duration > 0) {
        const preview = (Number(seekEl.value) / 1000) * audio.duration;
        dockEl.querySelector('#mpCurTime').textContent = fmtTime(preview);
      }
    });
    seekEl.addEventListener('change', () => {
      isSeeking = false;
      if (Number.isFinite(audio.duration) && audio.duration > 0) {
        audio.currentTime = (Number(seekEl.value) / 1000) * audio.duration;
      }
    });
    const volEl = dockEl.querySelector('#mpVol');
    volEl.value = String(state.volume);
    audio.volume = state.volume;
    audio.muted = state.muted;
    volEl.addEventListener('input', () => {
      state.volume = Number(volEl.value);
      audio.volume = state.volume;
      if (state.volume > 0 && audio.muted) {
        audio.muted = false;
        state.muted = false;
      }
      savePrefs();
      syncDockUI();
    });
    dockEl.querySelector('#mpMuteBtn').addEventListener('click', () => {
      state.muted = !audio.muted;
      audio.muted = state.muted;
      savePrefs();
      syncDockUI();
    });

    lyricsPopEl.querySelector('#mpCloseLyrics').addEventListener('click', () => togglePopover('lyrics'));
    queuePopEl.querySelector('#mpCloseQueue').addEventListener('click', () => togglePopover('queue'));
    queuePopEl.querySelector('#mpClearQueue').addEventListener('click', () => {
      ++playSeq;
      state.queue.forEach(revokeLocalTrack);
      clearAudioAndLyrics();
      state.queue = [];
      state.currentIndex = -1;
      savePrefs();
      renderQueue();
      syncDockUI();
    });

    modalEl.querySelector('#mpCloseModal').addEventListener('click', closeModal);
    modalEl.addEventListener('click', e => { if (e.target === modalEl) closeModal(); });
    modalEl.querySelector('#mpPickLocalBtn').addEventListener('click', () => localFileInput.click());
    modalEl.querySelector('#mpPickLxBtn').addEventListener('click', () => lxFileInput.click());
    modalEl.querySelector('#mpImportLxUrlBtn').addEventListener('click', async () => {
      const inp = modalEl.querySelector('#mpLxUrlInput');
      const url = inp?.value?.trim();
      if (!url) { showToast('请先输入 LX .js 脚本链接'); return; }
      const statusEl = modalEl.querySelector('#mpImportStatus');
      if (statusEl) statusEl.textContent = '正在下载并校验远程脚本…';
      try {
        const res = await fetch('/api/player/sources/import-url', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ url }),
        });
        const data = await res.json();
        if (!res.ok || !data.ok) {
          if (statusEl) statusEl.textContent = data.error || '导入失败';
          showToast(data.error || '远程 LX 脚本导入失败', 4000);
          return;
        }
        if (inp) inp.value = '';
        if (statusEl) statusEl.textContent = `导入成功：${data.source?.name || '远程音源'}`;
        showToast(`已从链接导入音源：${data.source?.name || '远程音源'}`);
        refreshSources();
      } catch (err) {
        if (statusEl) statusEl.textContent = '请求失败：' + err.message;
      }
    });
    modalEl.querySelector('#mpPasteLxBtn').addEventListener('click', () => {
      const code = modalEl.querySelector('#mpLxCodeInput').value;
      importLxScript('custom-lx-source.js', code);
    });

    // Audio 事件同步
    audio.addEventListener('timeupdate', () => {
      const cur = audio.currentTime || 0;
      const dur = Number.isFinite(audio.duration) ? audio.duration : 0;
      if (!isSeeking) {
        dockEl.querySelector('#mpCurTime').textContent = fmtTime(cur);
        if (dur > 0) seekEl.value = String(Math.round((cur / dur) * 1000));
      }
      dockEl.querySelector('#mpDurTime').textContent = fmtTime(dur);
      updateActiveLyric(cur);
      emit('timeupdate', { currentTime: cur, duration: dur });
    });
    audio.addEventListener('play', () => {
      const cur = currentTrack();
      if (cur) emit('playstarted', { track: cur });
      syncDockUI();
    });
    audio.addEventListener('pause', syncDockUI);
    audio.addEventListener('ended', () => playNext(1, { auto: true }));
    audio.addEventListener('error', () => {
      if (audio.src) showToast('音频流播放失败，可尝试切换音源或重播');
      syncDockUI();
    });

    if ('mediaSession' in navigator) {
      try {
        navigator.mediaSession.setActionHandler('play', () => audio.play().catch(() => {}));
        navigator.mediaSession.setActionHandler('pause', () => audio.pause());
        navigator.mediaSession.setActionHandler('previoustrack', () => playNext(-1));
        navigator.mediaSession.setActionHandler('nexttrack', () => playNext(1));
      } catch (_) {}
    }

    syncDockUI();
  }

  function buildTrackFromRow(row, data, songs) {
    const fallbackArtist = data?.artist?.name || '';
    const fallbackSource = data?.source || 'netease';
    const idx = Number(row.dataset.track);
    const raw = songs[idx] || {};
    const title = raw.name || row.querySelector('.track-song-title')?.textContent?.trim() || '';
    const artist = raw.artist || fallbackArtist || '';
    const album = raw.album || data?._album?.name || '';
    const cover = raw.pic || data?._album?.pic || row.querySelector('.track-cover img')?.getAttribute('src') || '';
    const songId = raw.id || raw.mid || raw.songmid || raw.hash || '';
    const source = raw.source || fallbackSource;
    const key = `${source}::${songId || (title + '::' + artist)}`;
    return { key, title, artist, album, cover, songId, source };
  }

  /**
   * 无侵入地为舞台各场景注入试听与连播能力：
   * 1. 歌曲表格（.artist-track）：行内 ▶ 试听 + 整表连播；
   * 2. 歌单头部（.track-head）与专辑头部（.artist-info__actions）：「▶ 播放全部」；
   * 3. 单曲制作页（.song-maker-hero）：封面旁「▶ 试听原曲」。
   */
  function decorateStage() {
    decorateScheduled = false;
    const stage = document.getElementById('albStage');
    if (!stage) return;

    const data = window.__WORKBENCH_LAST_ARTIST__ || null;
    const songs = Array.isArray(data?.songs) ? data.songs : [];
    const cur = currentTrack();
    const isPlaying = !audio.paused && !audio.ended;

    // 暂停监听，彻底杜绝注入按钮引发的 MutationObserver 自触发循环
    if (stageObserver) stageObserver.disconnect();
    try {
      const rows = [...stage.querySelectorAll('.artist-track')];
      if (rows.length) {
        const pageTracks = rows.map(row => buildTrackFromRow(row, data, songs));
        const srcShortMap = { qq: 'QQ', '163': '网易', netease: '网易', migu: '咪咕', kugou: '酷狗', kuwo: '酷我' };
        rows.forEach((row, pos) => {
          const track = pageTracks[pos];
          const titleEl = row.querySelector('.track-song-title');
          const tagLabel = srcShortMap[track.source];
          if (titleEl && tagLabel && !titleEl.parentElement?.querySelector('.mp-src-tag')) {
            const tag = document.createElement('span');
            tag.className = 'mp-src-tag';
            tag.dataset.src = track.source === 'netease' ? '163' : track.source;
            tag.textContent = tagLabel;
            titleEl.after(tag);
          }
          const makeCell = row.querySelector('td.make');
          if (!makeCell || makeCell.querySelector('.mp-row-play')) return;
          const same = Boolean(cur && cur.key === track.key && isPlaying);
          const btn = document.createElement('button');
          btn.type = 'button';
          btn.className = same ? 'mp-row-play is-playing' : 'mp-row-play';
          btn.dataset.mpKey = track.key;
          btn.title = `播放《${track.title || '歌曲'}》（并加入当前列表连播）`;
          btn.setAttribute('aria-label', `播放 ${track.title}`);
          btn.textContent = same ? '❚❚' : '▶';
          btn.addEventListener('click', e => {
            e.preventDefault();
            e.stopPropagation();
            playQueue(pageTracks, pos);
          });
          makeCell.prepend(btn);
        });

        // 歌单头部「▶ 播放全部」按钮
        const trackHead = stage.querySelector('.track-head');
        if (trackHead && !trackHead.querySelector('.mp-play-all-btn')) {
          const playAllBtn = document.createElement('button');
          playAllBtn.type = 'button';
          playAllBtn.className = 'mp-play-all-btn';
          playAllBtn.textContent = '▶ 播放全部';
          playAllBtn.title = `连播当前列表共 ${pageTracks.length} 首`;
          playAllBtn.addEventListener('click', e => {
            e.preventDefault();
            e.stopPropagation();
            playQueue(pageTracks, 0);
          });
          trackHead.appendChild(playAllBtn);
        }

        // 专辑详情页头部「▶ 播放整张专辑」按钮
        if (data?._album) {
          const albActs = stage.querySelector('.artist-info__actions');
          if (albActs && !albActs.querySelector('.mp-play-all-btn')) {
            const albPlayBtn = document.createElement('button');
            albPlayBtn.type = 'button';
            albPlayBtn.className = 'mp-play-all-btn';
            albPlayBtn.textContent = '▶ 播放整张专辑';
            albPlayBtn.addEventListener('click', e => {
              e.preventDefault();
              e.stopPropagation();
              playQueue(pageTracks, 0);
            });
            albActs.appendChild(albPlayBtn);
          }
        }
      }

      // 仅针对单曲制作页（.song-maker-page，排除 openHotMaker 批量制作页）在「更换封面」旁挂载「▶ 试听原曲」
      const makerHero = stage.querySelector('.song-maker-hero');
      const isHotBatchMaker = Boolean(stage.querySelector('.hot-maker-count'));
      if (makerHero && !isHotBatchMaker && !makerHero.querySelector('.mp-maker-play')) {
        const headingText = makerHero.querySelector('h2')?.textContent?.trim() || '';
        const titleMatch = headingText.match(/^制作《(.+)》$/);
        const title = titleMatch ? titleMatch[1].trim() : '';
        if (title) {
          const metaParts = (makerHero.querySelector('p')?.textContent || '').split(/\s*·\s*/).map(s => s.trim()).filter(Boolean);
          const artist = metaParts[0] || data?.artist?.name || '';
          const album = metaParts[1] && metaParts[1] !== '单曲' ? metaParts[1] : '';
          const cover = safeUrl(makerHero.querySelector('.song-maker-cover img')?.getAttribute('src') || '');
          const matched = songs.find(s => s && s.name === title && (!artist || !s.artist || s.artist === artist)) || {};
          const songId = matched.id || matched.mid || matched.songmid || matched.hash || '';
          const source = matched.source || data?.source || 'netease';
          const key = `${source}::${songId || (title + '::' + artist)}`;
          const same = Boolean(cur && cur.key === key && isPlaying);
          const makerBtn = document.createElement('button');
          makerBtn.type = 'button';
          makerBtn.className = same ? 'mp-maker-play is-playing' : 'mp-maker-play';
          makerBtn.dataset.mpKey = key;
          makerBtn.textContent = same ? '❚❚ 暂停试听' : '▶ 试听原曲';
          makerBtn.addEventListener('click', e => {
            e.preventDefault();
            e.stopPropagation();
            playTrack({ key, title, artist, album, cover, songId, source });
          });
          const replaceBtn = makerHero.querySelector('.song-maker-replace');
          if (replaceBtn) replaceBtn.after(makerBtn);
          else makerHero.querySelector('div:last-child')?.appendChild(makerBtn);
        }
      }
    } finally {
      if (stageObserver) {
        stageObserver.takeRecords();
        stageObserver.observe(stage, { childList: true, subtree: true });
      }
    }
  }

  function scheduleDecorateStage() {
    if (decorateScheduled) return;
    decorateScheduled = true;
    requestAnimationFrame(decorateStage);
  }

  /**
   * 顶部搜索联想下拉（#searchPopover）：给单曲联想行挂载轻巧 ▶ 试听按钮
   */
  function decorateSearchPopover() {
    popoverScheduled = false;
    const pop = document.getElementById('searchPopover');
    if (!pop) return;
    const rows = pop.querySelectorAll('.search-popover__row[data-search-song]');
    if (!rows.length) return;
    const cur = currentTrack();
    const isPlaying = !audio.paused && !audio.ended;

    if (popoverObserver) popoverObserver.disconnect();
    try {
      rows.forEach(row => {
        if (row.querySelector('.mp-suggest-play')) return;
        const title = row.querySelector('b')?.textContent?.trim() || '';
        if (!title) return;
        const subRaw = row.querySelector('small')?.textContent || '';
        const sepIdx = subRaw.lastIndexOf(' · ');
        const artist = (sepIdx >= 0 ? subRaw.slice(0, sepIdx) : subRaw).trim();
        const album = (sepIdx >= 0 ? subRaw.slice(sepIdx + 3) : '').trim();
        const cover = safeUrl(row.querySelector('img')?.getAttribute('src') || '');
        const key = `auto::${title}::${artist}`;
        const same = Boolean(cur && cur.key === key && isPlaying);

        let pressedOnPlay = false;
        if (!row.dataset.mpGuard) {
          row.dataset.mpGuard = '1';
          row.addEventListener('click', e => {
            if (pressedOnPlay && !e.target.closest('.mp-suggest-play')) {
              pressedOnPlay = false;
              e.preventDefault();
              e.stopPropagation();
            }
          }, true);
        }

        const btn = document.createElement('span');
        btn.setAttribute('role', 'button');
        btn.tabIndex = 0;
        btn.className = same ? 'mp-suggest-play is-playing' : 'mp-suggest-play';
        btn.dataset.mpKey = key;
        btn.title = `试听《${title}》`;
        btn.setAttribute('aria-label', `试听 ${title}`);
        btn.textContent = same ? '❚❚' : '▶';
        const trigger = e => {
          pressedOnPlay = false;
          e.preventDefault();
          e.stopPropagation();
          playTrack({ key, title, artist, album, cover, songId: '', source: '' });
        };
        btn.addEventListener('pointerdown', e => {
          pressedOnPlay = true;
          e.stopPropagation();
          setTimeout(() => { pressedOnPlay = false; }, 450);
        });
        btn.addEventListener('click', trigger);
        btn.addEventListener('keydown', e => {
          if (e.key === 'Enter' || e.key === ' ') trigger(e);
        });
        row.appendChild(btn);
      });
    } finally {
      if (popoverObserver) {
        popoverObserver.takeRecords();
        popoverObserver.observe(pop, { childList: true, subtree: true });
      }
    }
  }

  function scheduleDecoratePopover() {
    if (popoverScheduled) return;
    popoverScheduled = true;
    requestAnimationFrame(decorateSearchPopover);
  }

  /**
   * 进入迷你 CD 设计台 iframe（#dwWrap.on）时自动将展开的播放条收起为右下角黑胶胶囊，
   * 持续播放不断音，同时避免遮挡设计台底部操作区。
   */
  function observeDesignStudio() {
    const dwWrap = document.getElementById('dwWrap');
    if (!dwWrap) return;
    let wasOn = dwWrap.classList.contains('on');
    new MutationObserver(() => {
      const isOn = dwWrap.classList.contains('on');
      if (isOn && !wasOn && !state.collapsed) {
        state.collapsed = true;
        state.activePopover = null;
        if (lyricsPopEl) lyricsPopEl.hidden = true;
        if (queuePopEl) queuePopEl.hidden = true;
        syncDockUI();
      }
      wasOn = isOn;
    }).observe(dwWrap, { attributes: true, attributeFilter: ['class'] });
  }

  function bindGlobalShortcuts() {
    document.addEventListener('keydown', e => {
      if (e.code !== 'Space' || e.ctrlKey || e.metaKey || e.altKey || e.shiftKey) return;
      if (modalEl && !modalEl.hidden) return;
      const active = document.activeElement;
      if (active && (active.isContentEditable || active.closest('input,textarea,select,button,a,summary,[role="button"],[role="slider"],[contenteditable="true"]'))) return;
      if (!currentTrack() && !state.queue.length) return;
      e.preventDefault();
      if (!currentTrack()) {
        playIndex(0);
      } else if (!audio.src) {
        playIndex(state.currentIndex);
      } else if (audio.paused) {
        audio.play().catch(() => {});
      } else {
        audio.pause();
      }
      syncDockUI();
    });
  }

  function togglePlay() {
    if (!currentTrack()) {
      if (state.queue.length) playIndex(0);
      else openModal();
      return;
    }
    if (!audio.src) {
      playIndex(state.currentIndex);
      return;
    }
    if (audio.paused) audio.play().catch(() => {});
    else audio.pause();
    syncDockUI();
  }

  function cyclePlayMode() {
    const order = ['list', 'single', 'shuffle'];
    state.playMode = order[(order.indexOf(state.playMode) + 1) % order.length];
    savePrefs();
    syncDockUI();
    return state.playMode;
  }

  function seekTo(sec) {
    if (Number.isFinite(sec) && Number.isFinite(audio.duration) && audio.duration > 0) {
      audio.currentTime = Math.max(0, Math.min(audio.duration, sec));
    }
  }

  function toggleMute() {
    state.muted = !audio.muted;
    audio.muted = state.muted;
    savePrefs();
    syncDockUI();
  }

  function makeMerchForTracks(label, tracks) {
    const list = (Array.isArray(tracks) ? tracks : []).filter(t => t && t.title);
    if (!list.length) {
      showToast('没有可制作周边的歌曲');
      return false;
    }
    // 先退出设计台（如正在设计台内）
    const dwWrap = document.getElementById('dwWrap');
    if (dwWrap && dwWrap.classList.contains('on')) {
      dwWrap.classList.remove('on');
      document.querySelector('main')?.classList.remove('studio-on');
    }
    const stage = document.getElementById('albStage');
    const content = document.getElementById('content');
    if (stage) stage.hidden = false;
    if (content) content.hidden = true;
    document.body.classList.add('has-music-result');
    document.querySelector('main')?.classList.add('music-search-active');

    const mapped = list.map(t => ({
      id: t.songId || '',
      name: t.title,
      artist: t.artist || '',
      album: t.album || '',
      pic: t.cover || '',
      source: t.source || '163',
    }));

    if (mapped.length === 1 && typeof window.showSongSearchStage === 'function') {
      window.showSongSearchStage(mapped[0].name, mapped, '');
      requestAnimationFrame(() => {
        document.querySelector('#albStage .artist-track[data-track="0"]')?.click();
      });
      return true;
    }
    if (typeof window.openHotMaker === 'function') {
      window.openHotMaker({ artist: { name: label || '自建歌单' }, songs: mapped }, mapped);
      return true;
    }
    showToast('当前页面未加载制作模块');
    return false;
  }

  window.WorkbenchPlayer = {
    audio,
    on,
    emit,
    safeUrl,
    escHtml,
    fmtTime,
    showToast,
    playTrack,
    playQueue,
    playIndex,
    playNext,
    togglePlay,
    cyclePlayMode,
    seekTo,
    toggleMute,
    openSources: openModal,
    importLocalFiles: handleLocalAudioFiles,
    makeMerchForTrack: track => makeMerchForTracks(track?.title || '单曲制作', track ? [track] : []),
    makeMerchForTracks,
    getCurrentTrack: currentTrack,
    getLyrics: () => state.lyrics.slice(),
    getActiveLyricIdx: () => state.activeLyricIdx,
    getQueue: () => state.queue.slice(),
    getState: () => ({
      queueLength: state.queue.length,
      currentIndex: state.currentIndex,
      paused: audio.paused,
      muted: audio.muted,
      volume: audio.volume,
      playMode: state.playMode,
      collapsed: state.collapsed,
      sourcesCount: state.sources.length,
    }),
  };

  window.addEventListener('beforeunload', () => {
    state.localObjectUrls.forEach(u => { try { URL.revokeObjectURL(u); } catch (_) {} });
    state.localObjectUrls.clear();
  });

  function boot() {
    loadPrefs();
    buildUI();
    refreshSources();
    decorateStage();
    decorateSearchPopover();
    observeDesignStudio();
    bindGlobalShortcuts();
    const stage = document.getElementById('albStage');
    if (stage) {
      stageObserver = new MutationObserver(scheduleDecorateStage);
      stageObserver.observe(stage, { childList: true, subtree: true });
    }
    const pop = document.getElementById('searchPopover');
    if (pop) {
      popoverObserver = new MutationObserver(scheduleDecoratePopover);
      popoverObserver.observe(pop, { childList: true, subtree: true });
    }
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', boot);
  } else {
    boot();
  }
})();
