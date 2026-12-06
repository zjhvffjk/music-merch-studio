/* 拾音工坊 · 统一工作台导航抽屉与播放器装扮中心（零空壳入口，全部真可用） */
(() => {
  const base = '/mini-mockup/player-skins/';
  const storageKey = 'fold-player-skin-reference';
  const escape = value => String(value ?? '').replace(/[&<>"']/g, c => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
  }[c]));

  const SVG = {
    home: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="m3 10.5 9-7 9 7"/><path d="M5 9.5V20h14V9.5"/></svg>',
    dress: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="8.5"/><circle cx="12" cy="12" r="2.5"/><path d="M12 3.5v3M12 17.5v3"/></svg>',
    library: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="6" height="16" rx="1.5"/><rect x="11" y="4" width="10" height="7" rx="1.5"/><rect x="11" y="13" width="10" height="7" rx="1.5"/></svg>',
    upload: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="M12 15V4"/><path d="m7.5 8.5 4.5-4.5 4.5 4.5"/><path d="M4 17v2a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1v-2"/></svg>',
    mockup: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="m12 3 9 4.8-9 4.8-9-4.8L12 3Z"/><path d="m3 12.6 9 4.8 9-4.8"/><path d="m3 17.2 9 4.8 9-4.8"/></svg>',
    cube: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3 4.5 7.2v9.6L12 21l7.5-4.2V7.2L12 3Z"/><path d="M12 12 4.5 7.2M12 12l7.5-4.8M12 12v9"/></svg>',
    watermark: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3 5 7v5c0 4.5 3 7.8 7 9 4-1.2 7-4.5 7-9V7l-7-4Z"/></svg>',
    theme: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="4"/><path d="M12 2.5v2M12 19.5v2M2.5 12h2M19.5 12h2"/></svg>'
  };

  const entries = [
    ['home', SVG.home, '工作台首页', '3D 唱片长廊'],
    ['dress', SVG.dress, '播放器装扮中心', '选择出图版式 ›'],
    ['library', SVG.library, '本机作品库', '检索与导出 ZIP ›'],
    ['customDesign', SVG.upload, '自定义封面设计', '上传本地图做迷你 CD ↗'],
    ['mockup', SVG.mockup, '九视图样机工作台', '4K 多视角效果图 ↗'],
    ['mini3d', SVG.cube, '3D 透明外壳预览', '实时壳体光影审阅 ↗']
  ];

  let catalog = null, loading = null, selection = null;
  let savedId = '';
  try { savedId = JSON.parse(localStorage.getItem(storageKey) || 'null')?.id || ''; } catch (_) {}
  const imageUrl = path => asset(base + path);

  function loadCatalog() {
    if (catalog) return Promise.resolve(catalog);
    if (loading) return loading;
    loading = fetch(imageUrl('catalog.json')).then(response => {
      if (!response.ok) throw new Error('样式目录加载失败');
      return response.json();
    }).then(data => {
      catalog = data;
      selection = data.skins.find(skin => skin.id === savedId) || null;
      syncMaker();
      return data;
    }).finally(() => { loading = null; });
    return loading;
  }

  function dialog(title, className = '') {
    const element = document.createElement('dialog');
    element.className = 'studio-dialog ' + className;
    element.setAttribute('aria-label', title);
    element.innerHTML = `<header class="studio-dialog-head"><h2>${escape(title)}</h2><button type="button" data-dialog-close aria-label="关闭${escape(title)}">×</button></header><div class="studio-dialog-body"></div>`;
    document.body.append(element);
    element.querySelector('[data-dialog-close]').onclick = () => element.close();
    element.addEventListener('click', event => { if (event.target === element) element.close(); });
    element.addEventListener('close', () => element.remove(), { once: true });
    element.showModal();
    return element;
  }

  function openDrawer() {
    const view = dialog('工作台导览', 'studio-drawer');
    const body = view.querySelector('.studio-dialog-body');
    body.innerHTML =
      '<div class="studio-drawer-banner"><b>拾音工坊 · FOLD</b><span>实体音乐周边 · 迷你 CD · 钥匙扣 · 印刷拼版</span></div>' +
      `<nav aria-label="工作台导览">${entries.map(([id, icon, name, status]) =>
        `<button type="button" class="studio-menu-item ${id === 'dress' ? 'is-featured' : ''}" data-menu="${id}"><i aria-hidden="true">${icon}</i><span>${name}</span><small>${status}</small></button>`
      ).join('')}</nav>` +
      `<footer class="studio-drawer-foot"><button type="button" data-watermark>${SVG.watermark}<span>商品图水印</span></button><button type="button" data-theme>${SVG.theme}<span>工作台主题</span></button></footer>`;

    body.querySelectorAll('[data-menu]').forEach(button => {
      button.onclick = () => {
        const id = button.dataset.menu;
        view.close();
        const jid = window.__latestMiniCdJid ? `?jid=${encodeURIComponent(window.__latestMiniCdJid)}` : '';
        if (id === 'home') return document.querySelector('#btnHome')?.click();
        if (id === 'dress') return openDress();
        if (id === 'library') return document.querySelector('#btnLib')?.click();
        if (id === 'customDesign') return window.open('/design', '_blank', 'noopener');
        if (id === 'mockup') return window.open('/mini-mockup/' + jid, '_blank', 'noopener');
        if (id === 'mini3d') return window.open('/mini3d/' + jid, '_blank', 'noopener');
      };
    });
    body.querySelector('[data-watermark]').onclick = () => {
      view.close();
      document.querySelector('#productWatermarkButton')?.click();
    };
    body.querySelector('[data-theme]').onclick = () => {
      view.close();
      document.querySelector('#workbenchThemes')?.showPopover();
    };
  }

  function preview(skin) {
    const view = dialog(skin.name, 'studio-preview-dialog');
    view.querySelector('.studio-dialog-body').innerHTML =
      `<img class="studio-skin-preview" src="${escape(imageUrl(skin.preview))}" alt="${escape(skin.name)}"><p class="studio-muted">原播放器演示素材，仅作样式参考；图中歌曲不会用于你的商品出图。</p>`;
  }

  function openDress() {
    const view = dialog('播放器装扮中心', 'studio-dress-dialog');
    const body = view.querySelector('.studio-dialog-body');
    let panel = '播放器样式', category = '推荐', draft = selection?.id || savedId || '';
    body.innerHTML = '<p class="studio-info-empty" role="status">正在加载播放器样式…</p>';
    loadCatalog().then(data => {
      if (!view.isConnected) return;
      if (!data.skins.some(skin => skin.id === draft)) draft = '';
      function render() {
        const list = category === '推荐' ? data.skins : data.skins.filter(skin => skin.category === category);
        const chosen = data.skins.find(skin => skin.id === draft);
        body.innerHTML =
          `<div class="studio-dress-panels" aria-label="装扮栏目">${data.panels.map(name => `<button type="button" data-panel="${escape(name)}" aria-pressed="${name === panel}">${escape(name)}</button>`).join('')}</div>` +
          '<p class="studio-reference-note">每款装扮都关联出图版式。示例图用于参考，新出图按对应风格重绘并带入当前歌曲的封面和文字。</p>' +
          (panel === '播放器样式'
            ? `<div class="studio-dress-cats" aria-label="样式分类">${data.categories.map(name => `<button type="button" data-category="${escape(name)}" aria-pressed="${name === category}">${escape(name)}</button>`).join('')}</div>` +
              `<div class="studio-dress-summary">${escape(category)} · ${list.length} 款样式</div>` +
              `<div class="studio-skin-grid">${list.map(skin => `<article class="studio-skin-card ${skin.id === draft ? 'is-selected' : ''}"><label><input type="radio" name="studio-player-skin" value="${escape(skin.id)}" ${skin.id === draft ? 'checked' : ''}><img loading="lazy" src="${escape(imageUrl(skin.preview))}" alt=""><b>${escape(skin.name)}</b><small>${escape(skin.category)} · 可出图</small></label><button type="button" data-preview="${escape(skin.id)}" aria-label="放大预览${escape(skin.name)}">放大预览</button></article>`).join('')}</div>` +
              (list.length ? '' : '<p class="studio-info-empty">此分类暂未采集到素材。</p>')
            : `<p class="studio-info-empty">「${escape(panel)}」暂未接入素材，请切换「播放器样式」选择可用版式。</p>`) +
          `<p class="studio-skin-source">素材来源：${escape(data.source)}<br>${escape(data.api_note || '')}</p>` +
          `<footer class="studio-dress-footer"><span>当前选择<b>${escape(chosen?.name || '默认样式')}</b></span><div><button type="button" data-reset>恢复默认</button><button type="button" data-cancel>取消</button><button type="button" data-confirm class="studio-primary">确定选择</button></div></footer>`;

        body.querySelectorAll('[data-panel]').forEach(button => { button.onclick = () => { panel = button.dataset.panel; render(); }; });
        body.querySelectorAll('[data-category]').forEach(button => { button.onclick = () => { category = button.dataset.category; render(); }; });
        body.querySelectorAll('input[name="studio-player-skin"]').forEach(input => { input.onchange = () => { draft = input.value; render(); }; });
        body.querySelectorAll('[data-preview]').forEach(button => { button.onclick = () => preview(data.skins.find(skin => skin.id === button.dataset.preview)); });
        body.querySelector('[data-reset]').onclick = () => { draft = ''; render(); };
        body.querySelector('[data-cancel]').onclick = () => view.close();
        body.querySelector('[data-confirm]').onclick = () => {
          const selected = data.skins.find(skin => skin.id === draft) || null;
          try { localStorage.setItem(storageKey, JSON.stringify(selected ? { id: selected.id } : null)); }
          catch (_) { return toast('浏览器未能保存选择，请检查存储空间后重试'); }
          selection = selected; savedId = selected?.id || ''; syncMaker(); view.close();
          toast(selected ? '已选择播放器样式：' + selected.name : '已恢复默认样式');
        };
      }
      render();
    }).catch(() => {
      if (!view.isConnected) return;
      body.innerHTML = '<p class="studio-info-empty">样式目录暂时未能加载。</p><button class="studio-setting" type="button">重试</button>';
      body.querySelector('button').onclick = () => { view.close(); openDress(); };
    });
  }

  function syncMaker() {
    document.querySelectorAll('.song-maker-page').forEach(page => {
      let card = page.querySelector('[data-player-skin-reference]');
      if (!card) {
        card = document.createElement('div');
        card.className = 'studio-maker-reference';
        card.setAttribute('data-player-skin-reference', '');
        page.querySelector('.song-maker-details')?.before(card);
      }
      const stamp = selection?.id || 'default';
      if (card.dataset.selection === stamp) return;
      card.dataset.selection = stamp;
      card.innerHTML = `${selection ? `<img src="${escape(imageUrl(selection.preview))}" alt="">` : ''}<span><b>播放器样式：${escape(selection?.name || '默认样式')}</b><small>${selection ? '新出图将应用这款版式，并带入当前歌曲。' : '使用工作台默认播放界面。'}</small></span><button type="button">更换样式</button>`;
      card.querySelector('button').onclick = openDress;
    });
  }

  const menuButton = document.createElement('button');
  menuButton.type = 'button';
  menuButton.className = 'studio-menu-trigger';
  menuButton.setAttribute('aria-label', '工作台菜单');
  menuButton.textContent = '☰';
  menuButton.onclick = openDrawer;
  document.querySelector('.bar')?.prepend(menuButton);

  const stage = document.querySelector('#albStage');
  if (stage) new MutationObserver(syncMaker).observe(stage, { childList: true, subtree: true });
  window.StudioMenu = { open: openDrawer, openDress, getSelectionId: () => savedId };
  if (savedId) loadCatalog().catch(() => {});
})();
