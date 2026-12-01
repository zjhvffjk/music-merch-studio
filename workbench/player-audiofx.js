/* ==========================================================================
   拾音工坊 · 模块 B：实时音频频谱可视化 + 10 段 EQ 均衡器 + 倍速控制
   - 纯前端 Web Audio API 实现，零服务器额外负载
   - 支持 6 套预设（平直 / 流行 / 摇滚 / 黑胶暖声 / 重低音 / 人声增强）
   - 支持 0.75x ~ 1.5x 播放倍速，所有偏好自动持久化到 localStorage
   ========================================================================== */
(() => {
  'use strict';

  const STORAGE_KEY = 'fold-music-audiofx-v1';
  const BANDS = [31, 62, 125, 250, 500, 1000, 2000, 4000, 8000, 16000];
  const BAND_LABELS = ['31', '62', '125', '250', '500', '1K', '2K', '4K', '8K', '16K'];
  const RATES = [0.75, 0.85, 1.0, 1.15, 1.25, 1.5];

  const PRESETS = {
    flat:   { label: '平直',     gains: [0, 0, 0, 0, 0, 0, 0, 0, 0, 0] },
    pop:    { label: '流行',     gains: [-1, 2, 4, 4, 2, 0, -1, 1, 2, 3] },
    rock:   { label: '摇滚',     gains: [4, 3, 2, 0, -1, 1, 3, 4, 4, 3] },
    vinyl:  { label: '黑胶暖声', gains: [3, 4, 2, 1, 0, -1, -2, -2, -3, -4] },
    bass:   { label: '重低音',   gains: [6, 5, 4, 2, 0, 0, 0, 0, 1, 1] },
    vocal:  { label: '人声增强', gains: [-2, -1, 0, 2, 4, 5, 4, 2, 0, -1] },
  };

  const fxState = {
    enabled: true,
    preset: 'flat',
    gains: [0, 0, 0, 0, 0, 0, 0, 0, 0, 0],
    rate: 1.0,
    open: false,
  };

  let audioCtx = null;
  let sourceNode = null;
  let analyser = null;
  let filters = [];
  let freqBuf = null;
  let panelEl = null;
  let panelCanvas = null;
  let rafId = 0;
  const externalCanvases = new Set();

  function clampGain(v) {
    const n = Number(v);
    if (!Number.isFinite(n)) return 0;
    return Math.max(-12, Math.min(12, Math.round(n * 2) / 2));
  }

  function loadPrefs() {
    try {
      const raw = localStorage.getItem(STORAGE_KEY);
      if (!raw) return;
      const saved = JSON.parse(raw);
      if (!saved || typeof saved !== 'object') return;
      if (typeof saved.enabled === 'boolean') fxState.enabled = saved.enabled;
      if (typeof saved.preset === 'string' && (PRESETS[saved.preset] || saved.preset === 'custom')) {
        fxState.preset = saved.preset;
      }
      if (Array.isArray(saved.gains) && saved.gains.length === BANDS.length) {
        fxState.gains = saved.gains.map(clampGain);
      }
      if (Number.isFinite(saved.rate) && saved.rate >= 0.5 && saved.rate <= 2.0) {
        fxState.rate = Math.round(saved.rate * 100) / 100;
      }
    } catch (_) {}
  }

  function savePrefs() {
    try {
      localStorage.setItem(STORAGE_KEY, JSON.stringify({
        enabled: fxState.enabled,
        preset: fxState.preset,
        gains: fxState.gains,
        rate: fxState.rate,
      }));
    } catch (_) {}
  }

  function getAudio() {
    return window.WorkbenchPlayer?.audio || null;
  }

  function ensureGraph() {
    if (audioCtx) {
      if (audioCtx.state === 'suspended') {
        audioCtx.resume().catch(() => {});
      }
      return true;
    }
    const audio = getAudio();
    const Ctx = window.AudioContext || window.webkitAudioContext;
    if (!audio || !Ctx) return false;
    try {
      audioCtx = new Ctx();
      sourceNode = audioCtx.createMediaElementSource(audio);
      filters = BANDS.map((freq, i) => {
        const node = audioCtx.createBiquadFilter();
        node.type = i === 0 ? 'lowshelf' : i === BANDS.length - 1 ? 'highshelf' : 'peaking';
        node.frequency.value = freq;
        node.Q.value = 1.4;
        node.gain.value = fxState.enabled ? fxState.gains[i] : 0;
        return node;
      });
      analyser = audioCtx.createAnalyser();
      analyser.fftSize = 256;
      analyser.smoothingTimeConstant = 0.82;
      freqBuf = new Uint8Array(analyser.frequencyBinCount);

      let prev = sourceNode;
      for (const f of filters) {
        prev.connect(f);
        prev = f;
      }
      prev.connect(analyser);
      analyser.connect(audioCtx.destination);
      return true;
    } catch (_) {
      audioCtx = null;
      return false;
    }
  }

  function applyFilters() {
    filters.forEach((f, i) => {
      f.gain.value = fxState.enabled ? fxState.gains[i] : 0;
    });
  }

  function applyRate() {
    const audio = getAudio();
    if (!audio) return;
    audio.playbackRate = fxState.rate;
    if ('preservesPitch' in audio) audio.preservesPitch = true;
  }

  function setPreset(key) {
    if (!PRESETS[key]) return;
    fxState.preset = key;
    fxState.gains = PRESETS[key].gains.slice();
    fxState.enabled = true;
    applyFilters();
    savePrefs();
    syncPanelUI();
  }

  function setBand(index, gainDb) {
    if (index < 0 || index >= BANDS.length) return;
    fxState.gains[index] = clampGain(gainDb);
    fxState.preset = 'custom';
    fxState.enabled = true;
    applyFilters();
    savePrefs();
    syncPanelUI();
  }

  function setEnabled(on) {
    fxState.enabled = Boolean(on);
    applyFilters();
    savePrefs();
    syncPanelUI();
  }

  function setRate(rate) {
    const r = Number(rate);
    if (!Number.isFinite(r) || r < 0.5 || r > 2.0) return;
    fxState.rate = Math.round(r * 100) / 100;
    applyRate();
    savePrefs();
    syncPanelUI();
  }

  function drawBars(canvas, data, accentColor, isPlaying) {
    if (!canvas) return;
    const ctx = canvas.getContext('2d');
    if (!ctx) return;
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const w = canvas.clientWidth || 320;
    const h = canvas.clientHeight || 56;
    if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) {
      canvas.width = Math.round(w * dpr);
      canvas.height = Math.round(h * dpr);
    }
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, w, h);

    const barCount = Math.max(24, Math.min(48, Math.floor(w / 8)));
    const gap = 3;
    const barW = Math.max(2, (w - gap * (barCount - 1)) / barCount);
    const grad = ctx.createLinearGradient(0, h, 0, 0);
    grad.addColorStop(0, 'rgba(69, 227, 194, 0.28)');
    grad.addColorStop(0.65, accentColor || '#45e3c2');
    grad.addColorStop(1, '#a7f3d0');
    ctx.fillStyle = grad;

    const now = performance.now() / 1000;
    for (let i = 0; i < barCount; i++) {
      let ratio = 0.08;
      if (data && isPlaying) {
        const bin = Math.min(data.length - 1, Math.floor((i / barCount) * data.length * 0.72));
        ratio = Math.max(0.08, data[bin] / 255);
      } else if (isPlaying) {
        ratio = 0.16 + 0.22 * Math.abs(Math.sin(now * 3.4 + i * 0.45));
      }
      const bh = Math.max(3, ratio * (h - 4));
      const x = i * (barW + gap);
      const y = h - bh;
      const r = Math.min(barW / 2, 3);
      ctx.beginPath();
      ctx.roundRect ? ctx.roundRect(x, y, barW, bh, r) : ctx.rect(x, y, barW, bh);
      ctx.fill();
    }
  }

  function hasActiveVisualizers() {
    if (panelEl && !panelEl.hidden) return true;
    for (const c of externalCanvases) {
      if (c && c.isConnected && c.offsetParent !== null) return true;
    }
    return false;
  }

  function tickSpectrum() {
    rafId = 0;
    if (!hasActiveVisualizers()) return;
    const audio = getAudio();
    const isPlaying = Boolean(audio && !audio.paused && !audio.ended);
    let data = null;
    if (analyser && freqBuf && isPlaying) {
      analyser.getByteFrequencyData(freqBuf);
      data = freqBuf;
    }
    const accent = getComputedStyle(document.documentElement).getPropertyValue('--mp-accent').trim() || '#45e3c2';
    if (panelCanvas && panelEl && !panelEl.hidden) {
      drawBars(panelCanvas, data, accent, isPlaying);
    }
    for (const c of externalCanvases) {
      if (c && c.isConnected && c.offsetParent !== null) {
        drawBars(c, data, accent, isPlaying);
      }
    }
    rafId = requestAnimationFrame(tickSpectrum);
  }

  function ensureLoop() {
    if (!rafId && hasActiveVisualizers()) {
      rafId = requestAnimationFrame(tickSpectrum);
    }
  }

  function syncPanelUI() {
    const fxBtn = document.getElementById('mpFxBtn');
    if (fxBtn) {
      const active = fxState.open || (fxState.enabled && fxState.preset !== 'flat') || fxState.rate !== 1;
      fxBtn.classList.toggle('is-active', active);
    }
    if (!panelEl) return;
    const enChk = panelEl.querySelector('#mpFxEnable');
    if (enChk) enChk.checked = fxState.enabled;
    panelEl.querySelectorAll('[data-eq-preset]').forEach(btn => {
      btn.classList.toggle('is-active', btn.dataset.eqPreset === fxState.preset);
    });
    panelEl.querySelectorAll('[data-eq-band]').forEach(inp => {
      const i = Number(inp.dataset.eqBand);
      inp.value = String(fxState.gains[i]);
      const valEl = panelEl.querySelector(`[data-eq-val="${i}"]`);
      if (valEl) valEl.textContent = `${fxState.gains[i] > 0 ? '+' : ''}${fxState.gains[i]}`;
    });
    panelEl.querySelectorAll('[data-fx-rate]').forEach(btn => {
      btn.classList.toggle('is-active', Number(btn.dataset.fxRate) === fxState.rate);
    });
  }

  function buildPanel() {
    if (panelEl) return;
    panelEl = document.createElement('div');
    panelEl.id = 'mpFxPopover';
    panelEl.className = 'mp-popover mp-fx-popover';
    panelEl.hidden = true;
    panelEl.innerHTML = `
      <div class="mp-popover__head">
        <span>实时频谱 · 10段 EQ 音效</span>
        <div class="mp-btn-row">
          <label class="mp-fx-switch"><input type="checkbox" id="mpFxEnable"> 启用EQ</label>
          <button type="button" class="mp-icon-btn" id="mpCloseFx">×</button>
        </div>
      </div>
      <div class="mp-popover__body">
        <canvas class="mp-fx-canvas" id="mpFxCanvas"></canvas>
        <div class="mp-fx-row">
          <span class="mp-fx-label">音效预设</span>
          <div class="mp-fx-chips">
            ${Object.entries(PRESETS).map(([k, v]) => `<button type="button" class="mp-pill-btn" data-eq-preset="${k}">${v.label}</button>`).join('')}
          </div>
        </div>
        <div class="mp-eq-grid">
          ${BANDS.map((_, i) => `
            <div class="mp-eq-col">
              <span class="mp-eq-val" data-eq-val="${i}">0</span>
              <input type="range" class="mp-eq-slider" data-eq-band="${i}" min="-12" max="12" step="0.5" value="0" aria-label="${BAND_LABELS[i]}Hz">
              <span class="mp-eq-hz">${BAND_LABELS[i]}</span>
            </div>`).join('')}
        </div>
        <div class="mp-fx-row" style="margin-top:10px">
          <span class="mp-fx-label">播放倍速</span>
          <div class="mp-fx-chips">
            ${RATES.map(r => `<button type="button" class="mp-pill-btn" data-fx-rate="${r}">${r}x</button>`).join('')}
          </div>
        </div>
      </div>
    `;
    document.body.appendChild(panelEl);
    panelCanvas = panelEl.querySelector('#mpFxCanvas');

    panelEl.querySelector('#mpCloseFx').addEventListener('click', closePanel);
    panelEl.querySelector('#mpFxEnable').addEventListener('change', e => {
      ensureGraph();
      setEnabled(e.target.checked);
    });
    panelEl.querySelectorAll('[data-eq-preset]').forEach(btn => {
      btn.addEventListener('click', () => {
        ensureGraph();
        setPreset(btn.dataset.eqPreset);
      });
    });
    panelEl.querySelectorAll('[data-eq-band]').forEach(inp => {
      inp.addEventListener('input', () => {
        ensureGraph();
        setBand(Number(inp.dataset.eqBand), Number(inp.value));
      });
    });
    panelEl.querySelectorAll('[data-fx-rate]').forEach(btn => {
      btn.addEventListener('click', () => setRate(Number(btn.dataset.fxRate)));
    });
    syncPanelUI();
  }

  function openPanel() {
    buildPanel();
    ensureGraph();
    fxState.open = true;
    panelEl.hidden = false;
    syncPanelUI();
    ensureLoop();
  }

  function closePanel() {
    fxState.open = false;
    if (panelEl) panelEl.hidden = true;
    syncPanelUI();
  }

  function togglePanel() {
    if (fxState.open) closePanel();
    else openPanel();
  }

  function registerCanvas(canvas) {
    if (!canvas) return () => {};
    externalCanvases.add(canvas);
    ensureLoop();
    return () => { externalCanvases.delete(canvas); };
  }

  function boot() {
    loadPrefs();
    buildPanel();
    applyRate();
    const mp = window.WorkbenchPlayer;
    if (mp) {
      mp.on('playstarted', () => {
        ensureGraph();
        applyRate();
        ensureLoop();
      });
      mp.on('statechange', st => {
        if (st?.isPlaying) ensureLoop();
      });
    }
    const fxBtn = document.getElementById('mpFxBtn');
    if (fxBtn && !fxBtn.dataset.fxBound) {
      fxBtn.dataset.fxBound = '1';
      fxBtn.addEventListener('click', togglePanel);
    }
    syncPanelUI();
  }

  window.WorkbenchAudioFX = {
    PRESETS,
    BANDS,
    RATES,
    openPanel,
    closePanel,
    togglePanel,
    setPreset,
    setBand,
    setEnabled,
    setRate,
    ensureGraph,
    registerCanvas,
    getState: () => ({
      enabled: fxState.enabled,
      preset: fxState.preset,
      gains: fxState.gains.slice(),
      rate: fxState.rate,
      open: fxState.open,
      hasAudioContext: Boolean(audioCtx),
    }),
  };

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', boot);
  } else {
    boot();
  }
})();
