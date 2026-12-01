/* ==========================================================================
   拾音工坊 · 专辑设计台（/design）交互增强脚本
   - 严格尊重用户「导出页保持紧凑文件列表、不直接铺图」的偏好：
     1. 导出页全部文件项（单张 & 批量商品图、打印文件、8 张原有素材）统一保持
        清爽紧凑的单行文件列表形态，页面不直接渲染缩略图、零预加载开销；
     2. 列表行移除一切单图 download 属性（下载统一走顶部总 ZIP），图片项提供
        按需「预览」按钮（点击才弹出高清灯箱加载单张原图，关闭即释放内存）与
        「打开」按钮；PDF 项仅保留「打开」；
     3. 同步 #mockupFrame 主题、支持印前校样 1:1 总览点击放大预览。
   ========================================================================== */
(() => {
  'use strict';

  const LIST_SELECTORS = '#mockupGallery, #dlList, #batchComparison, #batchCoverOverview, #batchProducts, #batchPrintFiles, #batchRawAssets';
  let lightboxEl = null;
  let previewItems = [];
  let currentIdx = 0;

  function isPdfAsset(url, fmt) {
    return /^pdf$/i.test(String(fmt || '').trim()) || /\.pdf(?:$|[?#&])/i.test(String(url || ''));
  }

  function ensureLightbox() {
    if (lightboxEl) return lightboxEl;
    const el = document.createElement('div');
    el.className = 'dg-lightbox';
    el.hidden = true;
    el.setAttribute('role', 'dialog');
    el.setAttribute('aria-modal', 'true');
    el.setAttribute('aria-label', '文件高清预览');
    el.innerHTML =
      '<div class="dg-lightbox__bar">' +
        '<div><b id="dgLbTitle">文件预览</b><small id="dgLbMeta"></small></div>' +
        '<div class="dg-lightbox__ops">' +
          '<a id="dgLbOpen" target="_blank" rel="noopener">打开</a>' +
          '<button type="button" id="dgLbClose">关闭</button>' +
        '</div>' +
      '</div>' +
      '<div class="dg-lightbox__stage">' +
        '<button type="button" class="dg-lightbox__nav dg-lightbox__nav--prev" id="dgLbPrev" aria-label="上一张">‹</button>' +
        '<img id="dgLbImg" alt="">' +
        '<button type="button" class="dg-lightbox__nav dg-lightbox__nav--next" id="dgLbNext" aria-label="下一张">›</button>' +
      '</div>';
    document.body.appendChild(el);

    const close = () => {
      el.hidden = true;
      el.classList.remove('is-open');
      const img = el.querySelector('#dgLbImg');
      if (img) img.removeAttribute('src');
    };
    el.querySelector('#dgLbClose').addEventListener('click', close);
    el.addEventListener('click', e => { if (e.target === el) close(); });
    el.querySelector('#dgLbPrev').addEventListener('click', () => stepLightbox(-1));
    el.querySelector('#dgLbNext').addEventListener('click', () => stepLightbox(1));

    document.addEventListener('keydown', e => {
      if (el.hidden) return;
      if (e.key === 'Escape') close();
      else if (e.key === 'ArrowLeft') stepLightbox(-1);
      else if (e.key === 'ArrowRight') stepLightbox(1);
    });

    lightboxEl = el;
    return el;
  }

  function syncLightboxViewport(el) {
    const stage = el.querySelector('.dg-lightbox__stage');
    const img = el.querySelector('#dgLbImg');
    if (!stage) return;
    if (window.self !== window.top && window.frameElement) {
      try {
        const parentH = window.top.innerHeight || 800;
        const rect = window.frameElement.getBoundingClientRect();
        const visTop = Math.max(0, -rect.top);
        const visBottom = Math.min(document.documentElement.clientHeight || window.innerHeight, parentH - rect.top);
        const visH = Math.max(360, visBottom - visTop);
        const stageH = Math.max(260, Math.min(580, visH - 130));
        const padTop = visTop + Math.max(16, Math.round((visH - (stageH + 70)) / 2));
        el.style.justifyContent = 'flex-start';
        el.style.paddingTop = `${padTop}px`;
        stage.style.height = `${stageH}px`;
        if (img) img.style.maxHeight = `${stageH}px`;
        return;
      } catch (_) {}
    }
    el.style.justifyContent = '';
    el.style.paddingTop = '';
    stage.style.height = '';
    if (img) img.style.maxHeight = '';
  }

  function showLightboxItem(idx) {
    if (!previewItems.length) return;
    currentIdx = (idx + previewItems.length) % previewItems.length;
    const item = previewItems[currentIdx];
    const el = ensureLightbox();
    el.querySelector('#dgLbTitle').textContent = item.title || '文件预览';
    el.querySelector('#dgLbMeta').textContent = `${currentIdx + 1} / ${previewItems.length}` + (item.meta ? ` · ${item.meta}` : '');
    el.querySelector('#dgLbImg').src = item.url;
    const openEl = el.querySelector('#dgLbOpen');
    openEl.href = item.url;
    openEl.removeAttribute('download');
    const navVisible = previewItems.length > 1;
    el.querySelector('#dgLbPrev').hidden = !navVisible;
    el.querySelector('#dgLbNext').hidden = !navVisible;
    syncLightboxViewport(el);
    el.hidden = false;
    el.classList.add('is-open');
  }

  function stepLightbox(delta) {
    if (previewItems.length <= 1) return;
    showLightboxItem(currentIdx + delta);
  }

  function openRowLightbox(clickedRow) {
    const scope = clickedRow.closest('#mod-export') || document;
    const rows = Array.from(scope.querySelectorAll('.dlItem.dg-list-row[data-dg-preview="1"]'));
    previewItems = rows.map(r => ({
      url: r.dataset.dgUrl || '',
      title: r.dataset.dgTitle || '',
      meta: r.dataset.dgMeta || '',
      fmt: r.dataset.dgFmt || 'PNG'
    })).filter(x => x.url);
    const index = Math.max(0, rows.indexOf(clickedRow));
    showLightboxItem(index);
  }

  function enhanceListRow(row) {
    if (!row || row.dataset.dgListReady) return;
    const openLink = row.querySelector('a[href]');
    const url = openLink?.getAttribute('href') || '';
    if (!url || url === '#') return;

    row.dataset.dgListReady = '1';
    row.classList.add('dg-list-row');

    // 若原代码在封面商品图行插入了缩略图 <img>，统一还原为紧凑文字徽章，确保导出页不铺图
    const thumb = row.querySelector('img.coverProductThumb');
    let badgeEl = row.querySelector('.ic');
    const inferredFmt = (badgeEl?.textContent || (url.toLowerCase().includes('.pdf') ? 'PDF' : url.toLowerCase().includes('.png') ? 'PNG' : 'JPEG')).trim();
    if (thumb) {
      const ic = document.createElement('div');
      ic.className = 'ic';
      ic.textContent = inferredFmt;
      thumb.replaceWith(ic);
      badgeEl = ic;
    }

    const title = row.querySelector('.t b')?.textContent?.trim() || '文件';
    const meta = row.querySelector('.t small')?.textContent?.trim() || '';
    const pdfMode = isPdfAsset(url, inferredFmt);

    row.dataset.dgUrl = url;
    row.dataset.dgTitle = title;
    row.dataset.dgMeta = meta;
    row.dataset.dgFmt = inferredFmt;

    // 移除单图 download 属性，下载统一走总 ZIP
    openLink.removeAttribute('download');
    openLink.setAttribute('target', '_blank');
    openLink.setAttribute('rel', 'noopener');
    openLink.textContent = '打开';

    const ops = document.createElement('div');
    ops.className = 'dg-list-ops';
    if (!pdfMode) {
      row.dataset.dgPreview = '1';
      const zoomBtn = document.createElement('button');
      zoomBtn.type = 'button';
      zoomBtn.className = 'dg-zoom-btn';
      zoomBtn.textContent = '预览';
      zoomBtn.addEventListener('click', () => openRowLightbox(row));
      ops.append(zoomBtn);
    }
    ops.append(openLink);
    row.append(ops);
  }

  function scanExportLists() {
    document.querySelectorAll(LIST_SELECTORS).forEach(container => {
      container.querySelectorAll('.dlItem').forEach(enhanceListRow);
    });
  }

  function initPrintZoomAndCleanup() {
    const tip = document.querySelector('.printTip');
    if (tip && tip.innerHTML.includes('🖨️')) {
      tip.innerHTML = tip.innerHTML.replace(/🖨️\s*/g, '');
    }
    const sheetImg = document.getElementById('imSheet');
    if (sheetImg && !sheetImg.dataset.dgZoom) {
      sheetImg.dataset.dgZoom = '1';
      sheetImg.addEventListener('click', () => {
        if (!sheetImg.src) return;
        previewItems = [{ url: sheetImg.src, title: '1:1 印刷版面总览', meta: '600 DPI · 含裁切线与 50mm 校验尺', fmt: 'PNG' }];
        showLightboxItem(0);
      });
    }
  }

  function boot() {
    scanExportLists();
    initPrintZoomAndCleanup();

    const exportMod = document.getElementById('mod-export');
    if (exportMod) {
      new MutationObserver(scanExportLists).observe(exportMod, { childList: true, subtree: true });
    }

    const mockFrame = document.getElementById('mockupFrame');
    if (mockFrame) {
      mockFrame.addEventListener('load', () => {
        window.StudioThemeSync?.broadcast(document.documentElement.getAttribute('data-theme') || 'dark');
      });
    }
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', boot);
  } else {
    boot();
  }
})();
