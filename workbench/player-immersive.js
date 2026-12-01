/* ==========================================================================
   拾音工坊 · 模块 A：全屏沉浸播放页（流体背景 + 黑胶唱盘 + Apple Music 大字歌词）
   - 订阅 WorkbenchPlayer 事件总线，与主播放器完全解耦
   - 支持一键将正在听的歌送入拾音工坊制作周边、切换纯歌词专注模式
   ========================================================================== */
(() => {
  'use strict';

  let overlayEl = null;
  let spectrumCanvas = null;
  let unregisterSpectrum = null;
  let isOpen = false;
  let lyricsOnly = false;
  let isSeeking = false;
  let lastPaletteUrl = '';
  let pipWindow = null;

  function mp() {
    return window.WorkbenchPlayer || null;
  }

  function esc(s) {
    return mp()?.escHtml
      ? mp().escHtml(s)
      : String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  }

  function fmt(sec) {
    return mp()?.fmtTime ? mp().fmtTime(sec) : '00:00';
  }

  /**
   * 根据封面图提取主色/辅色驱动流体背景；若图片跨域受限则基于歌名/地址生成和谐配色，永不报错。
   */
  function applyFluidPalette(coverUrl, seedText) {
    if (!overlayEl) return;
    const key = coverUrl || seedText || 'default';
    if (key === lastPaletteUrl) return;
    lastPaletteUrl = key;

    const applyHashPalette = () => {
      let h = 168;
      const str = String(seedText || coverUrl || 'fold');
      for (let i = 0; i < str.length; i++) h = (h * 31 + str.charCodeAt(i)) % 360;
      overlayEl.style.setProperty('--mpi-c1', `hsl(${h}, 72%, 46%)`);
      overlayEl.style.setProperty('--mpi-c2', `hsl(${(h + 48) % 360}, 68%, 42%)`);
      overlayEl.style.setProperty('--mpi-c3', `hsl(${(h + 115) % 360}, 62%, 38%)`);
    };

    if (!coverUrl || !mp()?.safeUrl?.(coverUrl)) {
      applyHashPalette();
      return;
    }

    const img = new Image();
    img.crossOrigin = 'anonymous';
    img.onload = () => {
      try {
        const c = document.createElement('canvas');
        c.width = 24;
        c.height = 24;
        const ctx = c.getContext('2d');
        ctx.drawImage(img, 0, 0, 24, 24);
        const px = ctx.getImageData(0, 0, 24, 24).data;
        let r1 = 0, g1 = 0, b1 = 0, n1 = 0;
        let r2 = 0, g2 = 0, b2 = 0, n2 = 0;
        for (let i = 0; i < px.length; i += 4) {
          const r = px[i], g = px[i + 1], b = px[i + 2];
          const lum = 0.299 * r + 0.587 * g + 0.114 * b;
          if (lum < 25 || lum > 240) continue;
          if (i < px.length / 2) { r1 += r; g1 += g; b1 += b; n1++; }
          else { r2 += r; g2 += g; b2 += b; n2++; }
        }
        if (n1 && n2) {
          const c1 = `rgb(${Math.round(r1 / n1)}, ${Math.round(g1 / n1)}, ${Math.round(b1 / n1)})`;
          const c2 = `rgb(${Math.round(r2 / n2)}, ${Math.round(g2 / n2)}, ${Math.round(b2 / n2)})`;
          overlayEl.style.setProperty('--mpi-c1', c1);
          overlayEl.style.setProperty('--mpi-c2', c2);
          overlayEl.style.setProperty('--mpi-c3', c1);
          return;
        }
      } catch (_) {}
      applyHashPalette();
    };
    img.onerror = applyHashPalette;
    img.src = coverUrl;
  }

  function renderCover(container, url) {
    if (!container) return;
    container.textContent = '';
    const clean = mp()?.safeUrl?.(url) || '';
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

  function renderLyrics() {
    if (!overlayEl) return;
    const wrap = overlayEl.querySelector('#mpiLyrics');
    if (!wrap) return;
    const list = mp()?.getLyrics?.() || [];
    const activeIdx = mp()?.getActiveLyricIdx?.() ?? -1;
    if (!list.length) {
      wrap.innerHTML = '<div class="mpi-lyric is-active">暂无同步歌词，享受纯音乐或切到下一首试试</div>';
      return;
    }
    wrap.innerHTML = list
      .map((l, i) => `<div class="mpi-lyric${i === activeIdx ? ' is-active' : ''}" data-mpi-idx="${i}">${esc(l.text)}${l.trans ? `<small>${esc(l.trans)}</small>` : ''}</div>`)
      .join('');
    wrap.querySelectorAll('[data-mpi-idx]').forEach(el => {
      el.addEventListener('click', () => {
        const line = list[Number(el.dataset.mpiIdx)];
        if (line && Number.isFinite(line.time)) mp()?.seekTo?.(line.time);
      });
    });
  }

  function syncActiveLyric(idx) {
    if (!overlayEl || overlayEl.hidden) return;
    const wrap = overlayEl.querySelector('#mpiLyrics');
    if (!wrap) return;
    wrap.querySelectorAll('.mpi-lyric').forEach((el, i) => {
      const on = i === idx;
      el.classList.toggle('is-active', on);
      if (on) el.scrollIntoView({ block: 'center', behavior: 'smooth' });
    });
  }

  function syncUI() {
    if (!overlayEl) return;
    const player = mp();
    const t = player?.getCurrentTrack?.() || null;
    const st = player?.getState?.() || {};
    const isPlaying = Boolean(!st.paused && t);

    overlayEl.classList.toggle('is-playing', isPlaying);
    overlayEl.classList.toggle('is-lyrics-only', lyricsOnly);
    overlayEl.querySelector('#mpiTitle').textContent = t ? t.title : '拾音沉浸播放';
    overlayEl.querySelector('#mpiSub').textContent = t
      ? [t.artist, t.album, t.providerLabel].filter(Boolean).join(' · ')
      : '去搜索歌手或歌曲点 ▶ 开始沉浸试听';
    overlayEl.querySelector('#mpiPlayBtn').textContent = isPlaying ? '❚❚' : '▶';
    const modeMap = { list: '循环', single: '单曲', shuffle: '随机' };
    overlayEl.querySelector('#mpiModeBtn').textContent = modeMap[st.playMode] || '循环';
    overlayEl.querySelector('#mpiLayoutBtn').classList.toggle('is-active', lyricsOnly);
    overlayEl.querySelector('#mpiLayoutBtn').textContent = lyricsOnly ? '黑胶视图' : '纯歌词';

    const labelEl = overlayEl.querySelector('#mpiVinylLabel');
    const coverUrl = t?.cover || '';
    if (labelEl && labelEl.dataset.cover !== coverUrl) {
      labelEl.dataset.cover = coverUrl;
      renderCover(labelEl, coverUrl);
    }
    applyFluidPalette(coverUrl, t ? `${t.title}-${t.artist}` : 'fold');

    const likeBtn = overlayEl.querySelector('#mpiLikeBtn');
    if (likeBtn && window.WorkbenchLibrary) {
      const liked = Boolean(t && window.WorkbenchLibrary.isLiked(t.key));
      likeBtn.classList.toggle('is-active', liked);
      likeBtn.textContent = liked ? '♥ 已喜欢' : '♡ 喜欢';
    }
  }

  function buildOverlay() {
    if (overlayEl) return;
    overlayEl = document.createElement('div');
    overlayEl.id = 'mpImmersiveOverlay';
    overlayEl.className = 'mpi-overlay';
    overlayEl.hidden = true;
    overlayEl.setAttribute('role', 'dialog');
    overlayEl.setAttribute('aria-modal', 'true');
    overlayEl.setAttribute('aria-label', '沉浸式全屏播放器');
    overlayEl.innerHTML = `
      <div class="mpi-bg">
        <div class="mpi-blob mpi-blob--1"></div>
        <div class="mpi-blob mpi-blob--2"></div>
        <div class="mpi-blob mpi-blob--3"></div>
      </div>
      <div class="mpi-scrim"></div>
      <div class="mpi-shell">
        <header class="mpi-top">
          <div class="mpi-top__left">
            <button type="button" class="mpi-chip" id="mpiCloseBtn">↓ 返回工作台</button>
            <button type="button" class="mpi-chip" id="mpiLayoutBtn">纯歌词</button>
          </div>
          <div class="mpi-top__right">
            <button type="button" class="mpi-chip" id="mpiLikeBtn">♡ 喜欢</button>
            <button type="button" class="mpi-chip" id="mpiLibBtn">歌单</button>
            <button type="button" class="mpi-chip" id="mpiFxBtn">频谱 / EQ</button>
            <button type="button" class="mpi-chip" id="mpiPipBtn" title="打开置顶桌面悬浮歌词窗">桌面词</button>
            <button type="button" class="mpi-chip mpi-chip--merch" id="mpiMerchBtn">✦ 做成音乐周边</button>
          </div>
        </header>

        <div class="mpi-main">
          <section class="mpi-stage-left">
            <div class="mpi-turntable">
              <div class="mpi-tonearm"></div>
              <div class="mpi-vinyl">
                <div class="mpi-vinyl__label" id="mpiVinylLabel">♪</div>
              </div>
            </div>
            <div class="mpi-song-meta">
              <h2 id="mpiTitle">拾音沉浸播放</h2>
              <p id="mpiSub">去搜索歌手或歌曲点 ▶ 开始沉浸试听</p>
            </div>
            <canvas class="mpi-spectrum" id="mpiSpectrum"></canvas>
          </section>

          <section class="mpi-lyrics-wrap" id="mpiLyrics">
            <div class="mpi-lyric is-active">暂无同步歌词</div>
          </section>
        </div>

        <footer class="mpi-bottom">
          <div class="mp-progress-row">
            <span id="mpiCurTime">00:00</span>
            <input type="range" class="mp-seek" id="mpiSeek" min="0" max="1000" value="0" aria-label="沉浸播放进度">
            <span id="mpiDurTime">00:00</span>
          </div>
          <div class="mp-controls">
            <button type="button" class="mp-icon-btn" id="mpiModeBtn" title="切换播放模式">循环</button>
            <button type="button" class="mp-icon-btn" id="mpiPrevBtn" title="上一首">⏮</button>
            <button type="button" class="mp-play-btn" id="mpiPlayBtn" title="播放 / 暂停">▶</button>
            <button type="button" class="mp-icon-btn" id="mpiNextBtn" title="下一首">⏭</button>
            <button type="button" class="mp-icon-btn" id="mpiSrcBtn" title="音源管理">源</button>
          </div>
        </footer>
      </div>
    `;
    document.body.appendChild(overlayEl);
    spectrumCanvas = overlayEl.querySelector('#mpiSpectrum');

    overlayEl.querySelector('#mpiCloseBtn').addEventListener('click', close);
    overlayEl.querySelector('#mpiLayoutBtn').addEventListener('click', () => {
      lyricsOnly = !lyricsOnly;
      syncUI();
    });
    overlayEl.querySelector('#mpiLikeBtn').addEventListener('click', () => {
      window.WorkbenchLibrary?.toggleLikeCurrent?.();
    });
    overlayEl.querySelector('#mpiLibBtn').addEventListener('click', () => {
      close();
      window.WorkbenchLibrary?.openDrawer?.('playlists');
    });
    overlayEl.querySelector('#mpiFxBtn').addEventListener('click', () => {
      window.WorkbenchAudioFX?.togglePanel?.();
    });
    overlayEl.querySelector('#mpiPipBtn').addEventListener('click', toggleDesktopLyrics);
    overlayEl.querySelector('#mpiMerchBtn').addEventListener('click', () => {
      const t = mp()?.getCurrentTrack?.();
      if (!t) {
        mp()?.showToast?.('请先选择一首歌曲再制作周边');
        return;
      }
      close();
      mp()?.makeMerchForTrack?.(t);
    });
    overlayEl.querySelector('#mpiModeBtn').addEventListener('click', () => mp()?.cyclePlayMode?.());
    overlayEl.querySelector('#mpiPrevBtn').addEventListener('click', () => mp()?.playNext?.(-1));
    overlayEl.querySelector('#mpiNextBtn').addEventListener('click', () => mp()?.playNext?.(1));
    overlayEl.querySelector('#mpiPlayBtn').addEventListener('click', () => mp()?.togglePlay?.());
    overlayEl.querySelector('#mpiSrcBtn').addEventListener('click', () => mp()?.openSources?.());

    const seekEl = overlayEl.querySelector('#mpiSeek');
    seekEl.addEventListener('pointerdown', () => { isSeeking = true; });
    const endSeek = () => { isSeeking = false; };
    seekEl.addEventListener('pointerup', endSeek);
    seekEl.addEventListener('pointercancel', endSeek);
    seekEl.addEventListener('input', () => {
      const dur = mp()?.audio?.duration || 0;
      if (Number.isFinite(dur) && dur > 0) {
        overlayEl.querySelector('#mpiCurTime').textContent = fmt((Number(seekEl.value) / 1000) * dur);
      }
    });
    seekEl.addEventListener('change', () => {
      isSeeking = false;
      const dur = mp()?.audio?.duration || 0;
      if (Number.isFinite(dur) && dur > 0) {
        mp()?.seekTo?.((Number(seekEl.value) / 1000) * dur);
      }
    });

    document.addEventListener('keydown', e => {
      if (e.key === 'Escape' && isOpen) close();
    });
  }

  function open() {
    buildOverlay();
    isOpen = true;
    overlayEl.hidden = false;
    syncUI();
    renderLyrics();
    if (window.WorkbenchAudioFX && spectrumCanvas && !unregisterSpectrum) {
      unregisterSpectrum = window.WorkbenchAudioFX.registerCanvas(spectrumCanvas);
    }
  }

  function close() {
    isOpen = false;
    if (overlayEl) overlayEl.hidden = true;
    if (unregisterSpectrum) {
      unregisterSpectrum();
      unregisterSpectrum = null;
    }
  }

  function syncPipWindow() {
    if (!pipWindow || pipWindow.closed) return;
    const doc = pipWindow.document;
    const player = mp();
    const t = player?.getCurrentTrack?.();
    const st = player?.getState?.() || {};
    const list = player?.getLyrics?.() || [];
    const idx = player?.getActiveLyricIdx?.() ?? -1;
    const curLine = idx >= 0 && list[idx] ? list[idx] : null;
    const nextLine = idx >= 0 && list[idx + 1] ? list[idx + 1] : (idx < 0 && list[0] ? list[0] : null);

    const titleEl = doc.getElementById('pipTitle');
    const lrcEl = doc.getElementById('pipLrc');
    const nextEl = doc.getElementById('pipNext');
    const playBtn = doc.getElementById('pipPlay');
    if (titleEl) titleEl.textContent = t ? `${t.title}${t.artist ? ' - ' + t.artist : ''}` : '拾音桌面歌词';
    if (lrcEl) lrcEl.textContent = curLine ? curLine.text : (t ? '♪ 正在播放，等待同步歌词…' : '暂未播放歌曲');
    if (nextEl) nextEl.textContent = curLine?.trans || nextLine?.text || '';
    if (playBtn) playBtn.textContent = (!st.paused && t) ? '❚❚' : '▶';
  }

  async function toggleDesktopLyrics() {
    if (pipWindow && !pipWindow.closed) {
      pipWindow.close();
      pipWindow = null;
      return;
    }
    if (!('documentPictureInPicture' in window)) {
      mp()?.showToast?.('当前浏览器不支持原生桌面画中画歌词，建议使用最新版 Chrome / Edge');
      return;
    }
    try {
      pipWindow = await window.documentPictureInPicture.requestWindow({ width: 390, height: 158 });
      const doc = pipWindow.document;
      doc.title = '拾音 · 桌面歌词';
      const style = doc.createElement('style');
      style.textContent = `
        body{margin:0;padding:12px 16px;background:radial-gradient(circle at 20% 20%,#112a2b,#0b1120 75%);color:#f8fafc;font:14px/1.45 "Microsoft YaHei",system-ui,sans-serif;display:flex;flex-direction:column;justify-content:space-between;height:100vh;box-sizing:border-box;user-select:none;overflow:hidden}
        .head{display:flex;align-items:center;justify-content:space-between;gap:8px;font-size:12px;color:#94a3b8}
        .head b{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:#e2e8f0}
        .ctrls{display:flex;gap:6px;flex:none}
        .ctrls button{width:26px;height:26px;border-radius:999px;border:1px solid rgba(255,255,255,.16);background:rgba(255,255,255,.08);color:#f8fafc;cursor:pointer;font-size:11px}
        .ctrls button:hover{border-color:#45e3c2;color:#45e3c2}
        .lrc{font-size:18px;font-weight:700;color:#45e3c2;text-align:center;margin:6px 0 2px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;text-shadow:0 4px 16px rgba(69,227,194,.3)}
        .nxt{font-size:12.5px;color:#94a3b8;text-align:center;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
      `;
      doc.head.appendChild(style);
      doc.body.innerHTML = `
        <div class="head"><b id="pipTitle">拾音桌面歌词</b><div class="ctrls"><button id="pipPrev" title="上一首">⏮</button><button id="pipPlay" title="播放/暂停">▶</button><button id="pipNextBtn" title="下一首">⏭</button></div></div>
        <div class="lrc" id="pipLrc">♪ 等待播放…</div>
        <div class="nxt" id="pipNext"></div>
      `;
      doc.getElementById('pipPrev').addEventListener('click', () => mp()?.playNext?.(-1));
      doc.getElementById('pipPlay').addEventListener('click', () => mp()?.togglePlay?.());
      doc.getElementById('pipNextBtn').addEventListener('click', () => mp()?.playNext?.(1));
      pipWindow.addEventListener('pagehide', () => { pipWindow = null; });
      syncPipWindow();
    } catch (err) {
      mp()?.showToast?.('打开桌面歌词失败：' + (err.message || err));
    }
  }

  function boot() {
    buildOverlay();
    const pipDockBtn = document.getElementById('mpPipLyricsBtn');
    if (pipDockBtn && !pipDockBtn.dataset.pipBound) {
      pipDockBtn.dataset.pipBound = '1';
      pipDockBtn.addEventListener('click', toggleDesktopLyrics);
    }
    const player = mp();
    if (!player) return;
    player.on('openimmersive', open);
    player.on('statechange', () => { if (isOpen) syncUI(); syncPipWindow(); });
    player.on('trackchange', () => { if (isOpen) { syncUI(); renderLyrics(); } syncPipWindow(); });
    player.on('lyricschange', () => { if (isOpen) renderLyrics(); syncPipWindow(); });
    player.on('lyricindex', ({ index }) => { syncActiveLyric(index); syncPipWindow(); });
    player.on('timeupdate', ({ currentTime, duration }) => {
      if (!isOpen || !overlayEl) return;
      if (!isSeeking) {
        overlayEl.querySelector('#mpiCurTime').textContent = fmt(currentTime);
        if (duration > 0) {
          overlayEl.querySelector('#mpiSeek').value = String(Math.round((currentTime / duration) * 1000));
        }
      }
      overlayEl.querySelector('#mpiDurTime').textContent = fmt(duration);
    });
  }

  window.WorkbenchImmersive = {
    open,
    close,
    toggle: () => (isOpen ? close() : open()),
    toggleDesktopLyrics,
    isOpen: () => isOpen,
  };

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', boot);
  } else {
    boot();
  }
})();
