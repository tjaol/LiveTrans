import { api, ensureContent, LANGS, CTRL } from './api.js';

const $ = (id) => document.getElementById(id);
for (const k of document.querySelectorAll('kbd')) if (k.textContent === 'Ctrl') k.textContent = CTRL;
const langName = (code) => {
  try {
    return new Intl.DisplayNames(['zh-CN'], { type: 'language' }).of(code);
  } catch {
    return code;
  }
};

for (const [code, name] of LANGS) $('target').add(new Option(name, code));

let tab = null;

async function send(type, extra = {}) {
  if (tab?.id == null) return null;
  if (!(await ensureContent(tab.id))) return null;
  try {
    return await chrome.tabs.sendMessage(tab.id, { type, ...extra });
  } catch {
    return null;
  }
}

function showPage(st) {
  let page = '浏览器内部页面无法翻译';
  if (st) {
    page = st.running ? (st.showOriginal ? '本页：显示原文' : '本页：已翻译') : '本页：未翻译';
    $('source').textContent = st.detected ? `自动检测（${langName(st.detected)}）` : '自动检测';
  }
  for (const id of ['translate', 'toggle']) $(id).disabled = !st;
  return page;
}

async function refresh() {
  const el = $('status');
  try {
    const ping = await api('/api/ping', {}, { timeout: 3000 });
    const cfg = await api('/api/config');
    $('target').value = cfg.target_lang;
    [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
    const st = tab?.id != null ? await ensureContent(tab.id) : null;
    el.textContent = `服务 v${ping.version} 已连接 · ${showPage(st)}`;
    el.className = '';
    const stats = await api('/api/stats');
    $('warn').hidden = !stats.mt_last_error;
    $('warn').textContent = stats.mt_last_error ? `机翻暂时不可用：${stats.mt_last_error}` : '';
  } catch (e) {
    el.textContent = e.message;
    el.className = 'err';
  }
}

$('translate').onclick = async () => { showPage(await send('translate')); refresh(); };
$('toggle').onclick = async () => { showPage(await send('toggle')); refresh(); };
$('options').onclick = () => chrome.runtime.openOptionsPage();
$('target').onchange = async () => {
  const lang = $('target').value;
  await api('/api/settings/set', { target_lang: lang });
  await send('setTarget', { lang }); // 当前页按新目标语言重新翻译
  refresh();
};
refresh();
