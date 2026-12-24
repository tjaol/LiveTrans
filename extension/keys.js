// 判断“单按一下 Ctrl”。必须在 document_start 注入：先于网页自己的脚本挂上监听，
// 否则网页可以拦下 Ctrl+C 里的 C、鼠标点击等事件，把用户的组合键伪装成单按 Ctrl，骗扩展发送文字。
(() => {
  'use strict';
  if (window.__livetransKeys) return;
  const keys = (window.__livetransKeys = { onCtrlTap: null }); // 由 content.js 填入
  let at = 0;
  let alone = false;
  const cancel = () => { alone = false; };

  // 只认用户真按的键（isTrusted），网页脚本伪造的一律忽略
  addEventListener('keydown', (e) => {
    if (!e.isTrusted) return;
    if (e.key !== 'Control') return cancel(); // Ctrl+C 等组合键
    if (!e.repeat) {
      at = performance.now();
      alone = true;
    }
  }, true);
  addEventListener('keyup', (e) => {
    if (!e.isTrusted) return;
    const tap = alone && e.key === 'Control' && performance.now() - at < 800;
    cancel();
    if (tap) keys.onCtrlTap?.();
  }, true);
  addEventListener('mousedown', cancel, true); // Ctrl+点击链接
  addEventListener('wheel', cancel, { capture: true, passive: true }); // Ctrl+滚轮缩放
  addEventListener('blur', cancel, true);
})();
