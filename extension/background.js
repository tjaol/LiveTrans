import { api, ensureContent, CTRL } from './api.js';

// content script 只能调这几个接口（设置、登录等只允许扩展自己的页面直接调用）
const CONTENT_PATHS = new Set(['/api/config', '/api/mt', '/api/verify']);

// 每个标签页是否处于“翻译模式”：按快捷键开启后，该标签页之后加载的网页也自动翻译。
// 存在 storage.session（浏览器关闭即清空），service worker 休眠也不丢。
const tabKey = (id) => `tabMode:${id}`;

async function tabMode(tabId, enabled) {
  if (enabled === undefined) return !!(await chrome.storage.session.get(tabKey(tabId)))[tabKey(tabId)];
  if (enabled) await chrome.storage.session.set({ [tabKey(tabId)]: true });
  else await chrome.storage.session.remove(tabKey(tabId));
  return enabled;
}

chrome.tabs.onRemoved.addListener((tabId) => chrome.storage.session.remove(tabKey(tabId)));

// 工具栏图标角标：本标签页正在显示译文时显示“译”
function setBadge(tabId, active) {
  chrome.action.setBadgeText({ tabId, text: active ? '译' : '' }).catch(() => {});
  if (active) chrome.action.setBadgeBackgroundColor({ tabId, color: '#3b6fe0' }).catch(() => {});
  chrome.action.setTitle({ tabId, title: active ? `LiveTrans · 正在翻译（${CTRL}+Shift+Space 切换原文）` : 'LiveTrans' }).catch(() => {});
}

chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  if (msg?.type === 'badge') {
    if (sender.tab?.id != null && sender.frameId === 0) setBadge(sender.tab.id, !!msg.active);
    return false;
  }
  if (msg?.type === 'tabMode') {
    if (sender.tab?.id == null) return false;
    tabMode(sender.tab.id, msg.enabled).then(sendResponse, () => sendResponse(false));
    return true;
  }
  if (msg?.type !== 'api') return false;
  const fromContent = sender.id === chrome.runtime.id && sender.tab && !sender.url?.startsWith(chrome.runtime.getURL(''));
  if (fromContent && !CONTENT_PATHS.has(msg.path)) {
    sendResponse({ ok: false, error: 'path not allowed' });
    return false;
  }
  api(msg.path, msg.body).then(
    (data) => sendResponse({ ok: true, data }),
    (err) => sendResponse({ ok: false, error: String(err?.message || err) }),
  );
  return true; // 异步响应
});

// 快捷键（默认 Ctrl+Shift+Space）：没注入就先注入，再切换原文 / 译文
chrome.commands.onCommand.addListener(async (command, tab) => {
  if (command !== 'toggle-original') return;
  tab = tab?.id != null ? tab : (await chrome.tabs.query({ active: true, currentWindow: true }))[0];
  if (tab?.id == null) return;
  if (await ensureContent(tab.id)) chrome.tabs.sendMessage(tab.id, { type: 'toggle' }).catch(() => {});
});
