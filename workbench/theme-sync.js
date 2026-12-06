/* 全站唯一主题防白闪 + 跨层 iframe 实时同步脚本（wb-theme） */
(() => {
  'use strict';
  const root = document.documentElement;
  const normalize = theme => theme === 'amber' ? 'warm' : (['warm', 'light', 'mist'].includes(theme) ? theme : 'dark');
  const readTheme = () => {
    try {
      return normalize(localStorage.getItem('wb-theme'));
    } catch (_) {
      return 'dark';
    }
  };
  const broadcast = theme => {
    try {
      document.querySelectorAll('iframe').forEach(frame => {
        try {
          frame.contentWindow && frame.contentWindow.postMessage({ type: 'wb-theme-sync', theme }, '*');
        } catch (_) {}
        try {
          if (frame.contentDocument && frame.contentDocument.documentElement) {
            frame.contentDocument.documentElement.setAttribute('data-theme', theme);
          }
        } catch (_) {}
      });
    } catch (_) {}
  };
  const apply = theme => {
    const next = normalize(theme);
    if (root.getAttribute('data-theme') !== next) {
      root.setAttribute('data-theme', next);
    }
    broadcast(next);
  };
  apply(readTheme());

  window.addEventListener('storage', e => {
    if (e.key === 'wb-theme') apply(e.newValue || 'dark');
  });
  window.addEventListener('message', e => {
    if (e.data && e.data.type === 'wb-theme-sync') apply(e.data.theme);
  });
  new MutationObserver(() => {
    broadcast(root.getAttribute('data-theme') || 'dark');
  }).observe(root, { attributes: true, attributeFilter: ['data-theme'] });

  window.StudioThemeSync = { apply, readTheme, broadcast };
})();
