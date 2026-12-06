/* ==========================================================================
   拾音工坊 · V4 统一复用交互引擎
   - 直接 import('/mini-mockup/front-shell.js') 复用唯一官方透明外壳毫米坐标
   - Live Cover-Tinted Fluid Mesh Canvas（实时提取焦点方形专辑封面主色）
   - Interactive 3D Coverflow（滚轮 + 拖拽 + 键盘 + 点击 + 作品删除自动刷新）
   - 作品库弹窗实时搜索过滤 + 封面网格/列表双视图切换
   ========================================================================== */
(() => {
  'use strict';

  const RM = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  const FINE = window.matchMedia && window.matchMedia('(hover: hover) and (pointer: fine)').matches;

  const ICONS = {
    disc: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="2.6"/><path d="M12 3a9 9 0 0 1 6.36 2.64"/></svg>',
    menu: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" aria-hidden="true"><path d="M4 7h16M4 12h16M4 17h11"/></svg>',
    search: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/></svg>',
    sun: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="4"/><path d="M12 2.5v2M12 19.5v2M4.93 4.93l1.41 1.41M17.66 17.66l1.41 1.41M2.5 12h2M19.5 12h2M4.93 19.07l1.41-1.41M17.66 6.34l1.41-1.41"/></svg>',
    moon: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M20.5 14.2A8.5 8.5 0 0 1 9.8 3.5a8.5 8.5 0 1 0 10.7 10.7Z"/></svg>',
    cube: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 3 4.5 7.2v9.6L12 21l7.5-4.2V7.2L12 3Z"/><path d="M12 12 4.5 7.2M12 12l7.5-4.8M12 12v9"/></svg>',
    layers: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m12 3 9 4.8-9 4.8-9-4.8L12 3Z"/><path d="m3 12.6 9 4.8 9-4.8"/><path d="m3 17.2 9 4.8 9-4.8"/></svg>',
    dress: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="8.5"/><circle cx="12" cy="12" r="2.2"/><path d="M12 3.5v4M12 16.5v4"/></svg>',
    upload: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 15V4"/><path d="m7.5 8.5 4.5-4.5 4.5 4.5"/><path d="M4 17v2a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1v-2"/></svg>',
    left: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m15 18-6-6 6-6"/></svg>',
    right: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m9 18 6-6-6-6"/></svg>',
    arrowUpRight: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M7 17 17 7M8 7h9v9"/></svg>'
  };

  const escapeHtml = s => String(s ?? '').replace(/[&<>"']/g, ch => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
  }[ch]));

  const resolveAsset = url => {
    if (!url) return '';
    if (typeof window.asset === 'function') return window.asset(url);
    return url;
  };

  function loadImageSafe(src) {
    return new Promise((resolve, reject) => {
      const img = new Image();
      img.crossOrigin = 'anonymous';
      img.onload = () => resolve(img);
      img.onerror = reject;
      img.src = src;
    });
  }

  /* ========================================================================
     0. 1:1 沿用官方 /mini-mockup/online-reference-v30 正视图光学合成引擎
        与「正视图（封面）」导出商品图完全同源：
        - frontPaperQuad / frontTrayQuad 精确毫米纸面坐标 + frontSlotWindow 裁剪
        - 左侧透明槽精准裁切 part-strip.png「内盘底左端 8%」（绝不误切侧封文字）
        - 官方 paperRecess + frontRimOptics(multiply) + retainerGlints(screen)
     ======================================================================== */
  function extractRetainerEdges(canvas, { glintsOnly = false } = {}) {
    const ctx = canvas.getContext('2d', { willReadFrequently: true });
    const { width, height } = canvas;
    const pixels = ctx.getImageData(0, 0, width, height);
    const { data } = pixels;
    const luminance = new Float32Array(width * height);
    for (let i = 0, k = 0; i < luminance.length; i++, k += 4) {
      luminance[i] = (data[k] + data[k + 1] + data[k + 2]) / 3;
    }
    const radius = glintsOnly ? 2 : 3;
    const offsets = [radius, radius * width, radius * (width - 1), radius * (width + 1)];
    for (let y = 0; y < height; y++) for (let x = 0; x < width; x++) {
      const i = y * width + x, k = i * 4;
      let highlight = 0, shadow = 0;
      if (x >= radius && x < width - radius && y >= radius && y < height - radius) {
        for (const offset of offsets) {
          const a = luminance[i - offset], b = luminance[i + offset], value = luminance[i];
          highlight = Math.max(highlight, value - Math.max(a, b));
          shadow = Math.max(shadow, Math.min(a, b) - value);
        }
      }
      if (glintsOnly) {
        data[k] = data[k + 1] = data[k + 2] = 255;
        data[k + 3] = Math.min(142, Math.max(0, highlight - 9) * 4.6);
        continue;
      }
      const light = highlight >= shadow;
      const contrast = Math.max(0, (light ? highlight : shadow) - 5);
      data[k] = data[k + 1] = data[k + 2] = light ? 255 : 23;
      data[k + 3] = Math.min(light ? 112 : 155, contrast * (light ? 2.7 : 2.15));
    }
    ctx.putImageData(pixels, 0, 0);
  }

  function transparentHardwareLocal(canvas) {
    const ctx = canvas.getContext('2d', { willReadFrequently: true });
    const { width: w, height: h } = canvas;
    const p = ctx.getImageData(0, 0, w, h);
    const stride = w + 1;
    const sum = new Float64Array(stride * (h + 1));
    const gray = new Float32Array(w * h);
    for (let y = 0; y < h; y++) {
      let row = 0;
      for (let a = 0; a < w; a++) {
        const i = y * w + a, k = i * 4;
        gray[i] = (p.data[k] + p.data[k + 1] + p.data[k + 2]) / 3;
        row += gray[i];
        sum[(y + 1) * stride + a + 1] = sum[y * stride + a + 1] + row;
      }
    }
    const localMean = (a, y, r) => {
      const l = Math.max(0, a - r), rr = Math.min(w, a + r + 1);
      const t = Math.max(0, y - r), b = Math.min(h, y + r + 1);
      return (sum[b * stride + rr] - sum[t * stride + rr] - sum[b * stride + l] + sum[t * stride + l]) / ((rr - l) * (b - t));
    };
    const r = Math.max(8, Math.round(w * 18 / 1254));
    for (let y = 0; y < h; y++) for (let a = 0; a < w; a++) {
      const i = y * w + a, k = i * 4;
      const delta = gray[i] - localMean(a, y, r);
      const light = delta > 0;
      const alpha = Math.min(light ? 210 : 190, Math.max(0, Math.abs(delta) - 2) * (light ? 5 : 1.35));
      p.data[k] = p.data[k + 1] = p.data[k + 2] = light ? 255 : 55;
      p.data[k + 3] = alpha;
    }
    ctx.putImageData(p, 0, 0);
  }

  function buildPaperRecess(id, size = 512) {
    const c = document.createElement('canvas');
    c.width = c.height = size;
    const x = c.getContext('2d');
    const narrow = id === 'tray';
    const specs = [
      [0, 0, 0, size, 0.024, 0.30],
      [0, size, 0, 0, 0.018, 0.24],
      [0, 0, size, 0, narrow ? 0.12 : 0.018, narrow ? 0.34 : 0.24],
      [size, 0, 0, 0, narrow ? 0.10 : 0.016, narrow ? 0.30 : 0.20]
    ];
    for (const [x0, y0, x1, y1, depth, alpha] of specs) {
      const g = x.createLinearGradient(x0, y0, x1, y1);
      g.addColorStop(0, `rgba(12,18,23,${alpha})`);
      g.addColorStop(depth, 'rgba(12,18,23,0)');
      g.addColorStop(1, 'rgba(12,18,23,0)');
      x.fillStyle = g;
      x.fillRect(0, 0, size, size);
    }
    return c;
  }

  function quadToRect(quad, S) {
    const [p0, , p2] = quad;
    return [p0[0] * S, p0[1] * S, (p2[0] - p0[0]) * S, (p2[1] - p0[1]) * S];
  }

  let shellAssetsPromise = null;
  function getRealShellAssets() {
    if (shellAssetsPromise) return shellAssetsPromise;
    shellAssetsPromise = Promise.all([
      import('/mini-mockup/front-shell.js'),
      loadImageSafe('/mini-mockup/assets/front-shell-measured.webp')
    ]).then(([mod, shellImg]) => {
      const S = 720;
      const shell = mod.composeFrontShell(shellImg, S);
      const contour = mod.frontShellContour(S);
      const bounds = mod.frontShellBounds(S);

      const makeRim = (id, quad) => {
        const canvas = document.createElement('canvas');
        canvas.width = canvas.height = S;
        const ctx = canvas.getContext('2d', { willReadFrequently: true });
        ctx.drawImage(shell, 0, 0);
        if (id === 'front') extractRetainerEdges(canvas);
        else transparentHardwareLocal(canvas);

        const mask = document.createElement('canvas');
        mask.width = mask.height = S;
        const m = mask.getContext('2d');
        const [left, top, rw, rh] = quadToRect(quad, S);
        const right = left + rw, bottom = top + rh;
        const k = S / 1254;
        const sideDepth = (id === 'tray' ? 5 : 10) * k;
        for (const [x, y, dx, dy] of [
          [left, top, sideDepth, 0],
          [right, top, -sideDepth, 0],
          [left, top, 0, 12 * k],
          [left, bottom, 0, -10 * k]
        ]) {
          const fade = m.createLinearGradient(x, y, x + dx, y + dy);
          fade.addColorStop(0, '#fff');
          fade.addColorStop(1, '#fff0');
          m.fillStyle = fade;
          m.fillRect(left, top, rw, rh);
        }
        if (id === 'front') {
          m.fillStyle = '#fff';
          m.fill(mod.frontRetainerMask(S));
        }
        ctx.globalCompositeOperation = 'destination-in';
        ctx.drawImage(mask, 0, 0);
        return canvas;
      };

      const glints = document.createElement('canvas');
      glints.width = glints.height = S;
      const gx = glints.getContext('2d', { willReadFrequently: true });
      gx.drawImage(shell, 0, 0);
      extractRetainerEdges(glints, { glintsOnly: true });
      gx.globalCompositeOperation = 'destination-in';
      gx.fill(mod.frontRetainerMask(S));

      return {
        mod,
        shell,
        contour,
        bounds,
        size: S,
        recessFront: buildPaperRecess('front'),
        recessTray: buildPaperRecess('tray'),
        rimFront: makeRim('front', mod.frontPaperQuad),
        rimTray: makeRim('tray', mod.frontTrayQuad),
        glints
      };
    }).catch(() => null);
    return shellAssetsPromise;
  }

  function renderRealMiniCdCase(canvas, shellAssets, coverImg, stripImg) {
    const S = shellAssets.size;
    const { mod, shell, contour, bounds, recessFront, recessTray, rimFront, rimTray, glints } = shellAssets;
    canvas.width = canvas.height = S;
    const ctx = canvas.getContext('2d');
    ctx.clearRect(0, 0, S, S);
    ctx.imageSmoothingQuality = 'high';

    // 居中缩放，保留挂环耳与壳体完整边界（与官方 frontShellBounds 1:1 对齐）
    const bw = bounds.width;
    const bh = bounds.bottom - bounds.top;
    const scale = Math.min((S * 0.94) / bw, (S * 0.94) / bh);
    const ox = (S - bw * scale) / 2 - bounds.left * scale;
    const oy = (S - bh * scale) / 2 - bounds.top * scale;

    ctx.save();
    ctx.translate(ox, oy);
    ctx.scale(scale, scale);

    // 严格按官方外壳轮廓抠透背景与顶部挂环孔，不画多余白描边
    ctx.clip(contour, 'evenodd');
    ctx.drawImage(shell, 0, 0, S, S);

    // 1. 左侧透明槽（tray）：精准裁切 part-strip.png「内盘底」最左端 8%（SP.BACK_SEGS = [4.4, 49, 4.4, 4.4, 49]）
    const [tx, ty, tw, th] = quadToRect(mod.frontTrayQuad, S);
    const trayDrawn = Boolean((stripImg && stripImg.naturalWidth > 0) || (coverImg && coverImg.naturalWidth > 0));
    if (trayDrawn) {
      ctx.save();
      ctx.clip(mod.frontSlotWindow('tray', S));
      if (stripImg && stripImg.naturalWidth > 0) {
        const sw = stripImg.naturalWidth, sh = stripImg.naturalHeight;
        // 内盘底起始比例 62.2 / 111.2 = 0.5593525，宽度 49 / 111.2 = 0.4406475，取左端 8%
        const trayStart = 62.2 / 111.2;
        const trayCropW = (49 / 111.2) * 0.08;
        ctx.drawImage(stripImg, sw * trayStart, 0, sw * trayCropW, sh, tx, ty, tw, th);
      } else if (coverImg && coverImg.naturalWidth > 0) {
        const cw = coverImg.naturalWidth, ch = coverImg.naturalHeight;
        const isFold = cw > ch * 1.45;
        const sx = isFold ? Math.round(cw * 0.5) : 0;
        const sw = isFold ? Math.round(cw * 0.05) : Math.round(cw * 0.10);
        ctx.drawImage(coverImg, sx, 0, Math.max(1, sw), ch, tx, ty, tw, th);
      }
      ctx.globalAlpha = 0.32;
      ctx.drawImage(recessTray, tx, ty, tw, th);
      ctx.beginPath();
      ctx.rect(tx, ty, tw, th);
      ctx.clip();
      ctx.globalCompositeOperation = 'multiply';
      ctx.globalAlpha = 0.72;
      ctx.drawImage(rimTray, 0, 0);
      ctx.restore();
    }

    // 2. 正面 41×41mm 方形封面（front）：严格落于官方 frontPaperQuad 并叠加官方卡扣折射与镜面高光
    const [fx, fy, fw, fh] = quadToRect(mod.frontPaperQuad, S);
    if (coverImg && coverImg.naturalWidth > 0) {
      const cw = coverImg.naturalWidth, ch = coverImg.naturalHeight;
      const isFold = cw > ch * 1.45;
      const sx = isFold ? Math.floor(cw / 2) : 0;
      const sw = isFold ? (cw - sx) : cw;
      ctx.save();
      ctx.clip(mod.frontSlotWindow('front', S));
      ctx.drawImage(coverImg, sx, 0, sw, ch, fx, fy, fw, fh);
      ctx.globalAlpha = 0.48;
      ctx.drawImage(recessFront, fx, fy, fw, fh);
      ctx.beginPath();
      ctx.rect(fx, fy, fw, fh);
      ctx.clip();
      ctx.globalCompositeOperation = 'multiply';
      ctx.globalAlpha = 0.72;
      ctx.drawImage(rimFront, 0, 0);
      ctx.globalCompositeOperation = 'screen';
      ctx.globalAlpha = 0.84;
      ctx.drawImage(glints, 0, 0);
      ctx.restore();
    }

    ctx.restore();
  }

  /* ========================================================================
     1. 实时封面取色流体光场（Live Fluid Mesh Canvas）
     ======================================================================== */
  const fluidState = {
    cur: [[38, 198, 172], [62, 128, 232], [216, 152, 74]],
    target: [[38, 198, 172], [62, 128, 232], [216, 152, 74]]
  };

  function boostColor(r, g, b) {
    const avg = (r + g + b) / 3;
    const sat = 1.42;
    let nr = avg + (r - avg) * sat;
    let ng = avg + (g - avg) * sat;
    let nb = avg + (b - avg) * sat;
    const maxC = Math.max(nr, ng, nb, 1);
    if (maxC < 110) { const k = 110 / maxC; nr *= k; ng *= k; nb *= k; }
    return [
      Math.max(24, Math.min(240, Math.round(nr))),
      Math.max(24, Math.min(240, Math.round(ng))),
      Math.max(24, Math.min(240, Math.round(nb)))
    ];
  }

  function extractPaletteFromImage(imgEl, isFoldHalf) {
    try {
      if (!imgEl || !imgEl.complete || !imgEl.naturalWidth) return;
      const c = document.createElement('canvas');
      c.width = 12; c.height = 12;
      const ctx = c.getContext('2d', { willReadFrequently: true });
      const cw = imgEl.naturalWidth, ch = imgEl.naturalHeight;
      const sx = isFoldHalf && cw > ch * 1.45 ? cw * 0.5 : 0;
      const sw = isFoldHalf && cw > ch * 1.45 ? cw * 0.5 : cw;
      ctx.drawImage(imgEl, sx, 0, sw, ch, 0, 0, 12, 12);
      const data = ctx.getImageData(0, 0, 12, 12).data;
      const buckets = [{ r: 0, g: 0, b: 0, n: 0 }, { r: 0, g: 0, b: 0, n: 0 }, { r: 0, g: 0, b: 0, n: 0 }];
      for (let i = 0; i < data.length; i += 4) {
        if (data[i + 3] < 180) continue;
        const r = data[i], g = data[i + 1], b = data[i + 2];
        const lum = 0.299 * r + 0.587 * g + 0.114 * b;
        if (lum > 238 || lum < 16) continue;
        const idx = ((i / 4) % 3) | 0;
        buckets[idx].r += r; buckets[idx].g += g; buckets[idx].b += b; buckets[idx].n++;
      }
      fluidState.target = buckets.map((bk, idx) => bk.n ? boostColor(bk.r / bk.n, bk.g / bk.n, bk.b / bk.n) : fluidState.target[idx]);
    } catch (_) {}
  }

  function initFluidStage() {
    if (document.querySelector('.glass-stage-bg')) return;
    const bg = document.createElement('div');
    bg.className = 'glass-stage-bg';
    bg.setAttribute('aria-hidden', 'true');
    bg.innerHTML = '<canvas id="glassFluidCanvas"></canvas><div class="glass-stage-vignette"></div><div class="glass-stage-grain"></div>';
    document.body.prepend(bg);

    const canvas = bg.querySelector('#glassFluidCanvas');
    const ctx = canvas.getContext('2d');
    if (!ctx) return;

    let w = 0, h = 0;
    const resize = () => {
      w = Math.max(320, Math.round(window.innerWidth * 0.35));
      h = Math.max(200, Math.round(window.innerHeight * 0.35));
      canvas.width = w; canvas.height = h;
    };
    resize();
    window.addEventListener('resize', resize, { passive: true });

    let t = 0;
    const renderFrame = () => {
      const isDark = document.documentElement.getAttribute('data-theme') === 'dark';
      ctx.clearRect(0, 0, w, h);
      for (let i = 0; i < 3; i++) for (let c = 0; c < 3; c++) {
        fluidState.cur[i][c] += (fluidState.target[i][c] - fluidState.cur[i][c]) * 0.035;
      }
      const orbs = [
        { x: w * (0.28 + Math.sin(t * 0.35) * 0.14), y: h * (0.28 + Math.cos(t * 0.27) * 0.12), r: Math.max(w, h) * 0.56, rgb: fluidState.cur[0], alpha: isDark ? 0.38 : 0.25 },
        { x: w * (0.72 + Math.cos(t * 0.31) * 0.13), y: h * (0.34 + Math.sin(t * 0.24) * 0.14), r: Math.max(w, h) * 0.52, rgb: fluidState.cur[1], alpha: isDark ? 0.34 : 0.23 },
        { x: w * (0.50 + Math.sin(t * 0.22 + 1.4) * 0.18), y: h * (0.76 + Math.cos(t * 0.29) * 0.10), r: Math.max(w, h) * 0.48, rgb: fluidState.cur[2], alpha: isDark ? 0.24 : 0.19 }
      ];
      ctx.globalCompositeOperation = isDark ? 'screen' : 'multiply';
      for (const o of orbs) {
        const [r, g, b] = o.rgb.map(v => Math.round(v));
        const grad = ctx.createRadialGradient(o.x, o.y, 0, o.x, o.y, o.r);
        grad.addColorStop(0, `rgba(${r},${g},${b},${o.alpha})`);
        grad.addColorStop(0.55, `rgba(${r},${g},${b},${(o.alpha * 0.32).toFixed(3)})`);
        grad.addColorStop(1, `rgba(${r},${g},${b},0)`);
        ctx.fillStyle = grad;
        ctx.fillRect(0, 0, w, h);
      }
      ctx.globalCompositeOperation = 'source-over';
    };

    renderFrame();
    if (RM) return;
    let rafId = 0;
    const loop = () => {
      rafId = requestAnimationFrame(loop);
      if (document.hidden) return;
      t += 0.012;
      renderFrame();
    };
    rafId = requestAnimationFrame(loop);
    window.addEventListener('beforeunload', () => cancelAnimationFrame(rafId));
  }

  /* ========================================================================
     2. 悬浮玻璃导航岛 + 线性 SVG 图标 + 跨 iframe 主题联动
     ======================================================================== */
  function initThemeAndIsland() {
    const root = document.documentElement;
    const themeBtn = document.getElementById('btnTheme');
    const syncThemeButton = () => {
      if (!themeBtn) return;
      const theme = root.getAttribute('data-theme') || 'dark';
      const choices = document.querySelectorAll('#workbenchThemes [data-theme-choice]');
      for (const choice of choices) {
        const active = choice.dataset.themeChoice === theme;
        choice.setAttribute('aria-pressed', String(active));
        if (active) themeBtn.innerHTML = (theme === 'dark' ? ICONS.moon : ICONS.sun) + '<span>' + choice.textContent + '</span>';
      }
    };
    syncThemeButton();
    if (themeBtn) themeBtn.addEventListener('click', () => setTimeout(syncThemeButton, 0));
    new MutationObserver(syncThemeButton).observe(root, { attributes: true, attributeFilter: ['data-theme'] });

    const frame = document.getElementById('dwFrame');
    if (frame) frame.addEventListener('load', () => window.StudioThemeSync?.broadcast(root.getAttribute('data-theme') || 'dark'));

    const searchIcon = document.querySelector('.global-search__icon');
    if (searchIcon) searchIcon.innerHTML = ICONS.search;

    const searchBox = document.getElementById('globalSearchBox');
    if (searchBox && !searchBox.querySelector('.global-search__kbd')) {
      const kbd = document.createElement('kbd');
      kbd.className = 'global-search__kbd';
      kbd.textContent = '/';
      kbd.setAttribute('aria-hidden', 'true');
      searchBox.appendChild(kbd);
    }

    const bar = document.querySelector('.bar');
    if (bar && !bar.querySelector('.glass-brand')) {
      const brand = document.createElement('button');
      brand.type = 'button';
      brand.className = 'glass-brand';
      brand.setAttribute('aria-label', '返回拾音工坊首页');
      brand.innerHTML = `<span class="glass-brand__mark">${ICONS.disc}</span><span class="glass-brand__copy"><b>拾音工坊</b><small>FOLD STUDIO</small></span>`;
      brand.addEventListener('click', () => document.getElementById('btnHome')?.click());
      const trigger = bar.querySelector('.studio-menu-trigger');
      if (trigger && trigger.nextSibling) bar.insertBefore(brand, trigger.nextSibling);
      else bar.prepend(brand);
    }

    const upgradeMenuIcon = () => {
      const trigger = document.querySelector('.studio-menu-trigger');
      if (trigger && !trigger.dataset.glassIcon) {
        trigger.dataset.glassIcon = '1';
        trigger.innerHTML = ICONS.menu;
      }
    };
    upgradeMenuIcon();
    setTimeout(upgradeMenuIcon, 120);

    document.addEventListener('keydown', event => {
      const tag = (document.activeElement?.tagName || '').toLowerCase();
      if (tag === 'input' || tag === 'textarea' || tag === 'select' || document.activeElement?.isContentEditable) return;
      if (event.key === '/' && !event.ctrlKey && !event.metaKey && !event.altKey) {
        const input = document.getElementById('globalSearch');
        if (input) { event.preventDefault(); input.focus(); input.select(); }
      }
    });
  }

  function attachGlassGlint(el) {
    if (!el || el.dataset.glassGlint) return;
    el.dataset.glassGlint = '1';
    el.classList.add('glass-glint');
    if (RM || !FINE) return;
    el.addEventListener('pointermove', e => {
      const rect = el.getBoundingClientRect();
      el.style.setProperty('--gx', `${((e.clientX - rect.left) / rect.width) * 100}%`);
      el.style.setProperty('--gy', `${((e.clientY - rect.top) / rect.height) * 100}%`);
    }, { passive: true });
  }

  /* ========================================================================
     3. 首屏 3D 唱片长廊（滚轮 + 拖拽 + 键盘 + 作品变更刷新）+ 非对称 Bento
     ======================================================================== */
  let refreshCoverflowFn = null;

  async function initSpatialHeroAndBento() {
    const hero = document.querySelector('.discover-home');
    const content = document.getElementById('content');
    if (!hero || !content || hero.dataset.spatialBuilt) return;
    hero.dataset.spatialBuilt = '1';

    const eyebrow = hero.querySelector('.discover-home__eyebrow');
    const h2 = hero.querySelector('h2');
    const desc = hero.querySelector('p');
    if (eyebrow) eyebrow.textContent = 'FOLD RECORD WORKS · 实体音乐周边工作台';
    if (h2) h2.innerHTML = '将一段旋律，<br>装进透明晶体。';

    const head = document.createElement('div');
    head.className = 'spatial-hero-head';
    const headLeft = document.createElement('div');
    headLeft.className = 'spatial-hero-head__left';
    if (eyebrow) headLeft.appendChild(eyebrow);
    if (h2) headLeft.appendChild(h2);
    if (desc) headLeft.appendChild(desc);

    const specs = document.createElement('div');
    specs.className = 'spatial-hero-specs';
    specs.innerHTML =
      '<div><span>MOCKUP</span><b>4096 PX</b></div><i aria-hidden="true"></i>' +
      '<div><span>PRINT</span><b>600 DPI</b></div><i aria-hidden="true"></i>' +
      '<div><span>WORKS</span><b id="glassWorksCount">--</b></div>';

    head.appendChild(headLeft);
    head.appendChild(specs);

    const arena = document.createElement('div');
    arena.className = 'coverflow-arena';
    arena.innerHTML =
      `<button type="button" class="cf-arrow cf-arrow--prev" id="cfPrev" aria-label="上一张唱片">${ICONS.left}</button>` +
      '<div class="coverflow-track" id="cfTrack"></div>' +
      `<button type="button" class="cf-arrow cf-arrow--next" id="cfNext" aria-label="下一张唱片">${ICONS.right}</button>`;

    const dock = document.createElement('div');
    dock.className = 'coverflow-dock';
    dock.innerHTML =
      '<div class="coverflow-dock__meta">' +
        '<span class="coverflow-dock__tag" id="cfDockTag">迷你 CD</span>' +
        '<div class="coverflow-dock__text"><b id="cfDockTitle">正在载入本机唱片库…</b><small id="cfDockSub">透明挂环壳 · 600 DPI 拼版 · 4K 商品图</small></div>' +
      '</div>' +
      '<div class="coverflow-dock__dots" id="cfDockDots"></div>' +
      '<div class="coverflow-dock__actions">' +
        `<button type="button" class="glass-pill-ghost" id="cfListenBtn" title="直接试听当前选中的唱片曲目"><span>▶ 试听</span></button>` +
        `<button type="button" class="glass-pill-primary" id="cfOpenBtn"><span>打开制作结果</span>${ICONS.arrowUpRight}</button>` +
      '</div>';

    hero.innerHTML = '';
    hero.appendChild(head);
    hero.appendChild(arena);
    hero.appendChild(dock);

    const bento = document.createElement('section');
    bento.className = 'spatial-bento';
    bento.setAttribute('aria-label', '歌手选碟台与快捷工坊');

    const leftCard = document.createElement('div');
    leftCard.className = 'bento-card';
    attachGlassGlint(leftCard);
    const existingArtists = document.querySelector('.discover-artists');
    if (existingArtists) leftCard.appendChild(existingArtists);
    const musicShelf = document.createElement('div');
    musicShelf.id = 'homeMusicShelf';
    musicShelf.className = 'home-music-shelf';
    leftCard.appendChild(musicShelf);

    const rightCard = document.createElement('div');
    rightCard.className = 'bento-card';
    attachGlassGlint(rightCard);
    rightCard.innerHTML =
      '<div class="bento-head"><h3>快捷工坊</h3><span>STUDIO MODULES</span></div>' +
      '<div class="bento-tools">' +
        `<button type="button" class="bento-tile bento-tile--accent" data-shortcut="customDesign"><div class="bento-tile__top"><span class="bento-tile__ico">${ICONS.upload}</span><span class="bento-tile__arr">↗</span></div><div><b>自定义封面设计</b><small>传本地图直接做迷你 CD</small></div></button>` +
        `<button type="button" class="bento-tile" data-shortcut="dress"><div class="bento-tile__top"><span class="bento-tile__ico">${ICONS.dress}</span><span class="bento-tile__arr">›</span></div><div><b>播放器装扮中心</b><small>切换钥匙扣播放器皮肤</small></div></button>` +
        `<button type="button" class="bento-tile" data-shortcut="mockup"><div class="bento-tile__top"><span class="bento-tile__ico">${ICONS.layers}</span><span class="bento-tile__arr">↗</span></div><div><b>九视图样机</b><small>多视角 4K 与合集海报</small></div></button>` +
        `<button type="button" class="bento-tile" data-shortcut="mini3d"><div class="bento-tile__top"><span class="bento-tile__ico">${ICONS.cube}</span><span class="bento-tile__arr">↗</span></div><div><b>3D 透明外壳</b><small>实时审阅壳体光影结构</small></div></button>` +
      '</div>';

    rightCard.addEventListener('click', e => {
      const btn = e.target.closest('[data-shortcut]');
      if (!btn) return;
      const t = btn.dataset.shortcut;
      const jid = window.__latestMiniCdJid ? `?jid=${encodeURIComponent(window.__latestMiniCdJid)}` : '';
      if (t === 'mini3d') window.open('/mini3d/' + jid, '_blank', 'noopener');
      else if (t === 'mockup') window.open('/mini-mockup/' + jid, '_blank', 'noopener');
      else if (t === 'customDesign') window.open('/design', '_blank', 'noopener');
      else if (t === 'dress') window.StudioMenu?.openDress?.();
    });

    bento.appendChild(leftCard);
    bento.appendChild(rightCard);
    content.appendChild(bento);

    refreshCoverflowFn = () => mountCoverflowItems(arena, dock);
    await refreshCoverflowFn();
  }

  let coverflowKeyBound = false;
  let coverflowStepFn = null;

  async function mountCoverflowItems(arena, dock) {
    const track = arena.querySelector('#cfTrack');
    const dotsEl = dock.querySelector('#cfDockDots');
    const tagEl = dock.querySelector('#cfDockTag');
    const titleEl = dock.querySelector('#cfDockTitle');
    const subEl = dock.querySelector('#cfDockSub');
    const openBtn = dock.querySelector('#cfOpenBtn');
    const countEl = document.getElementById('glassWorksCount');

    const [shellAssets, jobsData] = await Promise.all([
      getRealShellAssets(),
      (typeof window.jget === 'function'
        ? window.jget('/api/jobs', 12000)
        : fetch('/api/jobs', { cache: 'no-store' }).then(r => r.json())
      ).catch(() => null)
    ]);

    const all = (jobsData && Array.isArray(jobsData.jobs) ? jobsData.jobs : (jobsData?.items || []))
      .filter(j => j && !j.empty);
    const latestMini = all.find(j => j.cat === 'minicd' && !j.batch && j.id);
    if (latestMini) window.__latestMiniCdJid = latestMini.id;
    if (countEl) countEl.textContent = String(all.length).padStart(2, '0');

    let items = all.filter(j => j.coverUrl || j.thumb).slice(0, 7).map(j => {
      const isMini = j.cat === 'minicd';
      const partCover = (j.parts || []).find(p => /^cover/.test(p.key))?.url || '';
      const partDisc = (j.parts || []).find(p => /^disc/.test(p.key))?.url || '';
      const partStrip = (j.parts || []).find(p => /^strip/.test(p.key))?.url || '';
      return {
        id: j.id,
        cat: j.cat || 'work',
        tag: isMini ? '迷你 CD' : (j.mode === 'album' ? '专辑周边' : '单曲周边'),
        title: j.title || '未命名作品',
        artist: j.artist || '',
        sub: [j.created || '', isMini ? '透明挂环三件套 · 600 DPI 拼版' : '钥匙扣 / 黑胶 / 商品图'].filter(Boolean).join(' · '),
        coverSrc: resolveAsset(j.coverUrl || partCover || j.thumb || ''),
        discSrc: resolveAsset(j.discUrl || partDisc || ''),
        stripSrc: resolveAsset(j.stripUrl || partStrip || ''),
        isFoldCover: Boolean(j.coverUrl || partCover),
        coverImg: null,
        action: () => {
          if (isMini && typeof window.libOpenStudio === 'function') window.libOpenStudio(j.id);
          else if (typeof window.libOpenWork === 'function') window.libOpenWork(j.id);
          else document.getElementById('btnLib')?.click();
        }
      };
    });

    if (!items.length) {
      items = ['周杰伦', '陈奕迅', '林俊杰', 'G-DRAGON', 'Taylor Swift'].map(name => ({
        id: name, cat: 'artist', tag: '精选歌手', title: name,
        sub: '点击进入歌手主页，选择歌曲或专辑制作周边',
        coverSrc: '', discSrc: '', stripSrc: '', isFoldCover: false, coverImg: null,
        action: () => window.goArtistPage && window.goArtistPage(name)
      }));
    }

    let activeIndex = items.length >= 3 ? Math.floor(items.length / 2) : 0;
    let dragging = false, dragStartX = 0, dragged = false, wheelLock = 0;

    track.innerHTML = items.map((item, idx) =>
      `<button type="button" class="cf-slide" data-cf-idx="${idx}" aria-label="${escapeHtml(item.title)}">` +
        `<div class="cf-disc${item.discSrc ? ' has-real-disc' : ''}" aria-hidden="true">` +
          '<div class="cf-disc__rotor">' +
            (item.discSrc ? `<img class="cf-disc__img" src="${escapeHtml(item.discSrc)}" alt="" crossorigin="anonymous">` : '') +
          '</div>' +
        '</div>' +
        '<div class="cf-real-shell"><canvas class="cf-shell-canvas" width="720" height="720"></canvas></div>' +
      '</button>'
    ).join('');

    dotsEl.innerHTML = items.map((item, idx) =>
      `<button type="button" data-cf-dot="${idx}" aria-label="切换到 ${escapeHtml(item.title)}"></button>`
    ).join('');

    const slides = Array.from(track.querySelectorAll('.cf-slide'));
    const dots = Array.from(dotsEl.querySelectorAll('button'));

    items.forEach((item, idx) => {
      const canvas = slides[idx]?.querySelector('.cf-shell-canvas');
      if (!canvas || !shellAssets) return;
      renderRealMiniCdCase(canvas, shellAssets, null, null);
      if (!item.coverSrc) return;
      Promise.all([
        loadImageSafe(item.coverSrc).catch(() => null),
        item.stripSrc ? loadImageSafe(item.stripSrc).catch(() => null) : Promise.resolve(null)
      ]).then(([coverImg, stripImg]) => {
        item.coverImg = coverImg;
        renderRealMiniCdCase(canvas, shellAssets, coverImg, stripImg);
        if (idx === activeIndex && coverImg) extractPaletteFromImage(coverImg, item.isFoldCover);
      });
    });

    const layout = () => {
      const n = items.length;
      slides.forEach((slide, i) => {
        let off = i - activeIndex;
        if (n >= 5) {
          if (off > n / 2) off -= n;
          if (off < -n / 2) off += n;
        }
        const abs = Math.abs(off);
        const sign = Math.sign(off);
        const clamped = Math.min(abs, 3);
        const tx = off * 196 - sign * (clamped > 1 ? (clamped - 1) * 30 : 0);
        const tz = off === 0 ? 84 : (-90 - clamped * 118);
        const ry = off === 0 ? 0 : (-sign * (32 + clamped * 6));
        const scale = off === 0 ? 1.05 : Math.max(0.75, 1 - clamped * 0.08);
        const opacity = abs > 3 ? 0 : Math.max(0.32, 1 - clamped * 0.24);

        slide.style.transform = `translate3d(${tx}px, 0, ${tz}px) rotateY(${ry}deg) scale(${scale})`;
        slide.style.zIndex = String(20 - Math.round(abs * 3));
        slide.style.opacity = String(opacity);
        slide.style.pointerEvents = abs > 3 ? 'none' : 'auto';
        slide.classList.toggle('is-active', off === 0);
        if (off !== 0) { slide.style.removeProperty('--rx'); slide.style.removeProperty('--ry'); }
      });

      dots.forEach((d, i) => d.classList.toggle('is-on', i === activeIndex));
      const current = items[activeIndex];
      if (current) {
        tagEl.textContent = current.tag;
        titleEl.textContent = current.title;
        subEl.textContent = current.sub;
        openBtn.querySelector('span').textContent = current.cat === 'artist' ? '进入歌手主页' : '打开制作结果';
        if (current.coverImg) extractPaletteFromImage(current.coverImg, current.isFoldCover);
      }
    };

    const step = delta => {
      activeIndex = (activeIndex + delta + items.length) % items.length;
      layout();
    };
    coverflowStepFn = step;

    slides.forEach((slide, idx) => {
      slide.addEventListener('click', () => {
        if (dragged) { dragged = false; return; }
        if (idx === activeIndex) items[activeIndex]?.action();
        else { activeIndex = idx; layout(); }
      });

      if (!RM && FINE) {
        slide.addEventListener('pointermove', e => {
          if (idx !== activeIndex || dragging) return;
          const rect = slide.getBoundingClientRect();
          const px = (e.clientX - rect.left) / rect.width - 0.5;
          const py = (e.clientY - rect.top) / rect.height - 0.5;
          slide.classList.add('is-tilting');
          slide.style.setProperty('--ry', `${(px * 18).toFixed(2)}deg`);
          slide.style.setProperty('--rx', `${(-py * 16).toFixed(2)}deg`);
          slide.style.setProperty('--sx', `${((px + 0.5) * 100).toFixed(1)}%`);
          slide.style.setProperty('--sy', `${((py + 0.5) * 100).toFixed(1)}%`);
        }, { passive: true });
        slide.addEventListener('pointerleave', () => {
          slide.classList.remove('is-tilting');
          slide.style.setProperty('--rx', '0deg');
          slide.style.setProperty('--ry', '0deg');
          slide.style.setProperty('--sx', '32%');
          slide.style.setProperty('--sy', '22%');
        });
      }
    });

    // 指针拖拽 & 滚轮切碟（支持触摸屏与桌面横向滚轮）
    if (!arena.dataset.gestureBound) {
      arena.dataset.gestureBound = '1';
      arena.addEventListener('pointerdown', e => {
        if (e.target.closest('.cf-arrow')) return;
        dragging = true; dragged = false; dragStartX = e.clientX;
      });
      arena.addEventListener('pointermove', e => {
        if (!dragging) return;
        const dx = e.clientX - dragStartX;
        if (Math.abs(dx) > 42) {
          dragged = true;
          dragging = false;
          coverflowStepFn && coverflowStepFn(dx < 0 ? 1 : -1);
        }
      }, { passive: true });
      window.addEventListener('pointerup', () => { dragging = false; });
      arena.addEventListener('wheel', e => {
        const horiz = Math.abs(e.deltaX) > Math.abs(e.deltaY) ? e.deltaX : (e.shiftKey ? e.deltaY : 0);
        if (Math.abs(horiz) < 12) return;
        e.preventDefault();
        const now = Date.now();
        if (now - wheelLock < 260) return;
        wheelLock = now;
        coverflowStepFn && coverflowStepFn(horiz > 0 ? 1 : -1);
      }, { passive: false });
    }

    dots.forEach((d, idx) => d.addEventListener('click', () => { activeIndex = idx; layout(); }));
    arena.querySelector('#cfPrev').onclick = () => step(-1);
    arena.querySelector('#cfNext').onclick = () => step(1);
    openBtn.onclick = () => items[activeIndex]?.action();
    const listenBtn = dock.querySelector('#cfListenBtn');
    if (listenBtn) {
      listenBtn.onclick = () => {
        const cur = items[activeIndex];
        if (!cur) return;
        if (cur.cat === 'artist') {
          cur.action();
          return;
        }
        const parts = String(cur.title || '').split(/\s*[—\-]\s*/);
        const title = (parts[0] || cur.title || '').trim();
        const artist = (cur.artist || parts[1] || '').trim();
        window.WorkbenchPlayer?.playTrack?.({
          key: `coverflow::${title}::${artist}`,
          title,
          artist,
          album: cur.title || '',
          cover: cur.coverSrc || '',
          songId: '',
          source: '',
        });
      };
    }

    if (!coverflowKeyBound) {
      coverflowKeyBound = true;
      document.addEventListener('keydown', e => {
        const tag = (document.activeElement?.tagName || '').toLowerCase();
        if (tag === 'input' || tag === 'textarea' || tag === 'select') return;
        if (document.body.classList.contains('has-music-result') || document.body.classList.contains('has-active-production')) return;
        if (document.getElementById('lib')?.classList.contains('on')) return;
        if (e.key === 'ArrowLeft') coverflowStepFn && coverflowStepFn(-1);
        else if (e.key === 'ArrowRight') coverflowStepFn && coverflowStepFn(1);
      });
    }

    layout();
  }

  /* ========================================================================
     4. 作品库增强：实时关键词搜索 + 封面网格/列表切换 + 删除同步首页长廊
     ======================================================================== */
  function initLibraryEnhancements() {
    const lib = document.getElementById('lib');
    const hd = lib?.querySelector('.libhd');
    const bd = document.getElementById('libbd');
    if (!lib || !hd || !bd || hd.querySelector('.lib-search')) return;

    const search = document.createElement('input');
    search.type = 'search';
    search.className = 'lib-search';
    search.placeholder = '筛选专辑、歌名或日期…';
    search.setAttribute('aria-label', '筛选作品库');

    const toggle = document.createElement('div');
    toggle.className = 'lib-view-toggle';
    toggle.innerHTML = '<button type="button" data-lib-view="list" class="on">列表</button><button type="button" data-lib-view="grid">网格</button>';

    const refreshBtn = document.getElementById('libRefresh');
    if (refreshBtn) {
      hd.insertBefore(search, refreshBtn);
      hd.insertBefore(toggle, refreshBtn);
    } else {
      hd.append(search, toggle);
    }

    // 作品库搜索接入 index.html 原生 libFiltered()（通过 window.setLibQuery），
    // 确保「全选当前筛选 / 反选 / 批量回收」严格只作用于当前可见结果
    const syncQuery = () => {
      const raw = search.value || '';
      if (typeof window.setLibQuery === 'function') {
        window.setLibQuery(raw);
        return;
      }
      // 兜底：若页面未暴露 setLibQuery 时才退回 DOM 显隐
      const q = raw.trim().toLowerCase();
      bd.querySelectorAll('.librow').forEach(row => {
        if (!q) { row.classList.remove('is-filtered-out'); return; }
        const txt = (row.textContent || '').toLowerCase();
        row.classList.toggle('is-filtered-out', !txt.includes(q));
      });
    };

    search.addEventListener('input', syncQuery);
    search.addEventListener('search', syncQuery);

    const savedView = localStorage.getItem('wb-lib-view') || 'list';
    const setView = mode => {
      bd.classList.toggle('is-grid', mode === 'grid');
      toggle.querySelectorAll('button').forEach(b => b.classList.toggle('on', b.dataset.libView === mode));
      try { localStorage.setItem('wb-lib-view', mode); } catch (_) {}
    };
    setView(savedView);
    toggle.addEventListener('click', e => {
      const btn = e.target.closest('[data-lib-view]');
      if (btn) setView(btn.dataset.libView);
    });

    // 监听 index.html 在刷新成功或真实回收完成后派发的事件，取代固定延迟盲猜
    document.addEventListener('workbench:library-changed', () => {
      if (typeof refreshCoverflowFn === 'function') refreshCoverflowFn();
    });
  }

  /* ========================================================================
     5. 内页封面取色与玻璃追光
     ======================================================================== */
  function observeSubPages() {
    const stage = document.getElementById('albStage');
    if (!stage) return;
    const enhanceStage = () => {
      stage.querySelectorAll('.song-maker-hero, .song-maker-product, .catalog-bio, .catalog-album-card').forEach(attachGlassGlint);
      const heroImg = stage.querySelector('.song-maker-cover img, .catalog-hero-bg, .artist-info__cover');
      if (heroImg && heroImg.src) {
        if (heroImg.complete && heroImg.naturalWidth) extractPaletteFromImage(heroImg, false);
        else heroImg.addEventListener('load', () => extractPaletteFromImage(heroImg, false), { once: true });
      }
    };
    new MutationObserver(enhanceStage).observe(stage, { childList: true, subtree: true });
  }

  function boot() {
    initFluidStage();
    initThemeAndIsland();
    initSpatialHeroAndBento();
    initLibraryEnhancements();
    observeSubPages();
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', boot);
  } else {
    boot();
  }
})();
