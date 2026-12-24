// 扩展页面（background / popup / options）直连本地 Python 服务。
export const DEFAULT_SERVER = 'http://127.0.0.1:8765';

export async function serverUrl() {
  const { server } = await chrome.storage.local.get('server');
  return (server || DEFAULT_SERVER).replace(/\/+$/, '');
}

// 扩展装上之前就打开的标签页里没有 content script：按需补注入。
// 返回 content script 的状态；页面不允许注入（chrome://、商店页等）时返回 null。
export async function ensureContent(tabId) {
  try {
    return await chrome.tabs.sendMessage(tabId, { type: 'status' });
  } catch { /* 未注入 */ }
  try {
    await chrome.scripting.insertCSS({ target: { tabId }, files: ['content.css'] });
    await chrome.scripting.executeScript({ target: { tabId }, files: ['keys.js', 'sites.js', 'content.js'] });
    return await chrome.tabs.sendMessage(tabId, { type: 'status' });
  } catch {
    return null;
  }
}

export const LANGS = [
  ['zh-CN', '简体中文'], ['zh-TW', '繁體中文'], ['en', 'English'], ['ja', '日本語'], ['ko', '한국어'],
  ['fr', 'Français'], ['de', 'Deutsch'], ['es', 'Español'], ['ru', 'Русский'], ['pt', 'Português'], ['it', 'Italiano'],
];

const PLATFORM = (globalThis.navigator?.userAgentData?.platform || globalThis.navigator?.platform || '').toLowerCase();
export const IS_MAC = PLATFORM.startsWith('mac');
export const IS_WIN = PLATFORM.startsWith('win');
// 快捷键里 Ctrl 的叫法：Mac 上是 Control 键（不是 Command）
export const CTRL = IS_MAC ? 'Control' : 'Ctrl';

export const NOT_RUNNING = IS_MAC
  ? '本地服务没有运行：在“终端”里运行 server/start.sh 启动（运行 server/autostart-on.sh 可设为登录后自动在后台启动）'
  : '本地服务没有运行：双击 server\\start.bat 启动（运行 server\\autostart-on.bat 可设为开机自动在后台启动）';

export async function api(path, body = {}, { timeout = 120000 } = {}) {
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), timeout);
  try {
    const res = await fetch((await serverUrl()) + path, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-LiveTrans': '1' },
      body: JSON.stringify(body),
      signal: ctrl.signal,
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(typeof data.detail === 'string' ? data.detail : `HTTP ${res.status}`);
    return data;
  } catch (e) {
    if (e.name === 'AbortError') throw new Error('请求超时');
    if (e instanceof TypeError) throw new Error(NOT_RUNNING);
    throw e;
  } finally {
    clearTimeout(timer);
  }
}
