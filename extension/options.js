import { api, serverUrl, DEFAULT_SERVER, CTRL, IS_WIN } from './api.js';

const $ = (id) => document.getElementById(id);
for (const el of document.querySelectorAll('.muted, label.inline')) {
  for (const n of el.childNodes) {
    if (n.nodeType === Node.TEXT_NODE) n.textContent = n.textContent.replaceAll('Ctrl+Shift+Space', `${CTRL}+Shift+Space`);
  }
}
if (!IS_WIN) $('desktop_overlay').closest('.row').style.display = 'none'; // 桌面翻译目前只有 Windows 版
const FIELDS = {
  text: ['target_lang', 'site_mode', 'base_url', 'model', 'chatgpt_model', 'chatgpt_effort', 'glossary'],
  bool: ['auto_translate', 'mark_fixed', 'llm_enabled', 'reverify_on_model_change', 'desktop_overlay'],
  int: ['batch_lines', 'batch_chars', 'timeout', 'llm_concurrency', 'cache_max'],
};
const STAT_LABELS = [
  ['mt_texts', '送机翻句数'], ['mt_cache_hits', '机翻缓存命中'], ['mt_failures', '机翻失败次数'],
  ['llm_requests', 'LLM 请求数'], ['llm_lines', '校验句数'], ['llm_fixed', '修正句数'], ['fix_rate', '修正率'],
  ['verify_cache_hits', '校验缓存命中'], ['llm_failures', 'LLM 失败批次'],
  ['input_tokens', '输入 token'], ['output_tokens', '输出 token'], ['cache_entries', '缓存条目'],
];

let current = null;

function backend() {
  return document.querySelector('input[name=llm_backend]:checked')?.value || 'openai';
}

function showBackend() {
  $('openaiBox').classList.toggle('hidden', backend() !== 'openai');
  $('chatgptBox').classList.toggle('hidden', backend() !== 'chatgpt');
}

// 下拉框里没有当前值时补一个选项，避免 value 赋值失败
function ensureOption(select, value, label = value) {
  if (value && ![...select.options].some((o) => o.value === value)) select.add(new Option(label, value));
}

let modelInfo = {};
let modelsLoaded = false;

async function loadModels() {
  const sel = $('chatgpt_model');
  const keep = sel.value || current?.chatgpt_model;
  try {
    const { models } = await api('/api/chatgpt/models');
    modelInfo = Object.fromEntries(models.map((m) => [m.slug, m]));
    sel.innerHTML = '';
    for (const m of models) sel.add(new Option(`${m.name}（${m.slug}）`, m.slug));
    if (keep && !modelInfo[keep]) ensureOption(sel, keep, `${keep}（当前账号不可用）`);
    sel.value = keep || models[0]?.slug || '';
    modelsLoaded = true;
    showModelDesc();
  } catch (e) {
    $('cgModelDesc').textContent = `获取模型列表失败：${e.message}`;
    $('cgModelDesc').className = 'err';
  }
}

function showModelDesc() {
  const m = modelInfo[$('chatgpt_model').value];
  $('cgModelDesc').textContent = m ? m.description : modelsLoaded ? '该模型不在当前账号的可用列表里' : '';
  $('cgModelDesc').className = m || !modelsLoaded ? 'muted' : 'err';
}

function fill(s) {
  current = s;
  ensureOption($('chatgpt_model'), s.chatgpt_model);
  for (const k of FIELDS.text) $(k).value = s[k] ?? '';
  showModelDesc();
  for (const k of FIELDS.bool) $(k).checked = !!s[k];
  for (const k of FIELDS.int) $(k).value = s[k];
  $('sites').value = (s.sites || []).join('\n');
  $('no_translate').value = (s.no_translate || []).join('\n');
  $('api_key').value = '';
  $('api_key').placeholder = s.api_key_set ? '已设置（留空不修改）' : '可留空（Ollama 不需要）';
  document.querySelector(`input[name=llm_backend][value=${s.llm_backend}]`).checked = true;
  showBackend();
}

function collect() {
  const patch = { llm_backend: backend() };
  for (const k of FIELDS.text) patch[k] = $(k).value.trim();
  for (const k of FIELDS.bool) patch[k] = $(k).checked;
  for (const k of FIELDS.int) patch[k] = parseInt($(k).value, 10);
  patch.sites = $('sites').value.split('\n').map((s) => s.trim()).filter(Boolean);
  patch.no_translate = $('no_translate').value.split('\n').map((s) => s.trim()).filter(Boolean);
  const key = $('api_key').value.trim();
  if (key) patch.api_key = key;
  return patch;
}

async function connect() {
  $('server').value = await serverUrl();
  try {
    const ping = await api('/api/ping', {}, { timeout: 3000 });
    $('serverStatus').textContent = `已连接（服务 v${ping.version}）`;
    $('serverStatus').className = 'ok';
    fill(await api('/api/settings/get'));
    $('settingsArea').classList.remove('hidden');
    $('savebar').classList.remove('hidden');
    refreshStats();
    refreshUsage();
    refreshChatGPT();
  } catch (e) {
    $('serverStatus').textContent = e.message;
    $('serverStatus').className = 'err';
    $('settingsArea').classList.add('hidden');
    $('savebar').classList.add('hidden');
  }
}

async function save() {
  try {
    const r = await api('/api/settings/set', collect());
    fill(r.settings);
    const badSites = (r.settings.sites || []).filter((s) => livetransSites.invalid(s));
    $('saveMsg').textContent = r.rejected.length ? `以下项无效未保存：${r.rejected.join(', ')}`
      : badSites.length ? `已保存，但站点列表里这几行不是完整域名，不起作用：${badSites.join('、')}`
      : '已保存（已打开的网页刷新后生效）';
    $('saveMsg').className = r.rejected.length || badSites.length ? 'err' : 'ok';
  } catch (e) {
    $('saveMsg').textContent = e.message;
    $('saveMsg').className = 'err';
  }
}

async function refreshStats() {
  try {
    const s = await api('/api/stats');
    $('stats').innerHTML = '';
    for (const [k, label] of STAT_LABELS) {
      const tr = document.createElement('tr');
      const v = k === 'fix_rate' ? `${(s[k] * 100).toFixed(1)}%` : String(s[k]);
      tr.innerHTML = '<td></td><td></td>';
      tr.children[0].textContent = label;
      tr.children[1].textContent = v;
      $('stats').appendChild(tr);
    }
    const hints = [];
    if (s.llm_lines >= 30 && s.fix_rate > 0.3) hints.push('修正率超过 30%，模型可能在乱改正确译文，建议换更大的模型。');
    if (s.input_tokens) hints.push(`输出 / 输入 token = ${(s.output_tokens / s.input_tokens * 100).toFixed(1)}%`);
    $('statsHint').textContent = hints.join(' ');
    const src = (s.mt_sources || []).map((p) => {
      const name = MT_NAMES[p.name] || p.name;
      const st = p.cooldown_left ? `被限流，${Math.ceil(p.cooldown_left / 60)} 分钟后重试` : '正常';
      return `${name}：${st}${p.name === s.mt_last_source ? '（最近使用）' : ''}`;
    });
    $('mtSources').textContent =
      (src.length ? `机翻来源 · ${src.join(' · ')}` : '') + (s.mt_last_error ? ` · 最近错误：${s.mt_last_error}` : '');
    $('mtSources').className = s.mt_last_error ? 'err' : 'muted';
  } catch { /* 服务断开时静默 */ }
}

const MT_NAMES = { 'google-dict': 'Google（主）', 'google-gtx': 'Google（备用）' };
const USAGE_COLS = [
  ['day', '日期'], ['mt_texts', '机翻句'], ['mt_cache_hits', '机翻缓存'], ['llm_lines', '校验句'],
  ['llm_fixed', '修正'], ['verify_cache_hits', '校验缓存'], ['input_tokens', '输入 token'], ['output_tokens', '输出 token'],
];

async function refreshUsage() {
  try {
    const { days } = await api('/api/usage');
    const table = $('usage');
    table.innerHTML = '';
    const row = (cells) => {
      const tr = document.createElement('tr');
      for (const c of cells) tr.appendChild(document.createElement('td')).textContent = c;
      table.appendChild(tr);
    };
    row(USAGE_COLS.map(([, l]) => l));
    if (!days.length) return row(['暂无记录']);
    const total = Object.fromEntries(USAGE_COLS.slice(1).map(([k]) => [k, 0]));
    for (const d of days) {
      row(USAGE_COLS.map(([k]) => (k === 'day' ? d.day : (d[k] || 0).toLocaleString())));
      for (const k in total) total[k] += d[k] || 0;
    }
    if (days.length > 1) row(['合计', ...USAGE_COLS.slice(1).map(([k]) => total[k].toLocaleString())]);
  } catch { /* 服务断开时静默 */ }
}

async function refreshChatGPT() {
  try {
    const s = await api('/api/chatgpt/status');
    const el = $('cgStatus');
    if (s.logged_in) {
      el.textContent = `已登录 ${s.email || ''}${s.plan ? `（${s.plan}）` : ''}`;
      el.className = 'ok';
    } else if (s.login_pending) {
      el.textContent = '等待浏览器完成登录…';
      el.className = 'muted';
    } else {
      el.textContent = s.last_error ? `未登录：${s.last_error}` : '未登录';
      el.className = s.last_error ? 'err' : 'muted';
    }
    $('cgLogin').classList.toggle('hidden', s.logged_in);
    $('cgLogout').classList.toggle('hidden', !s.logged_in);
    if (s.logged_in && !modelsLoaded) loadModels();
    return s;
  } catch { return null; }
}

$('saveServer').onclick = async () => {
  const v = $('server').value.trim() || DEFAULT_SERVER;
  await chrome.storage.local.set({ server: v });
  connect();
};
$('save').onclick = save;
document.querySelectorAll('input[name=llm_backend]').forEach((r) => (r.onchange = showBackend));

$('clearKey').onclick = async () => {
  const r = await api('/api/settings/set', { api_key: '' });
  fill(r.settings);
};

$('testLlm').onclick = async () => {
  const out = $('testOut');
  out.classList.remove('hidden');
  out.textContent = '保存设置并请求中…';
  await save(); // 测试用的是服务端已保存的设置，先存，避免测到旧后端
  try {
    const r = await api('/api/llm/test');
    const which = r.backend === 'chatgpt' ? 'ChatGPT 订阅' : 'OpenAI 兼容';
    out.textContent = r.ok
      ? `后端：${which}  模型：${r.model}  耗时 ${r.ms} ms  token 输入 ${r.input_tokens} / 输出 ${r.output_tokens}\n原始输出：\n${r.raw}\n\n采纳的修正：${JSON.stringify(r.fixes, null, 0)}\n（期望：第 1 行"银行"被改为"河岸"，第 2 行不动）`
      : `失败（后端：${which}）：${r.error}`;
  } catch (e) {
    out.textContent = `失败：${e.message}`;
  }
};

$('cgLogin').onclick = async () => {
  try {
    const { url } = await api('/api/chatgpt/login');
    chrome.tabs.create({ url });
    const timer = setInterval(async () => {
      const s = await refreshChatGPT();
      if (!s || !s.login_pending) clearInterval(timer);
    }, 2000);
  } catch (e) {
    $('cgStatus').textContent = e.message;
    $('cgStatus').className = 'err';
  }
};
$('cgLogout').onclick = async () => { await api('/api/chatgpt/logout'); refreshChatGPT(); };
$('cgListModels').onclick = loadModels;
$('chatgpt_model').onchange = showModelDesc;

$('resetStats').onclick = async () => { await api('/api/stats/reset'); refreshStats(); };
$('clearCache').onclick = async () => {
  await api('/api/cache/clear');
  $('cacheMsg').textContent = '缓存已清空';
  refreshStats();
};

setInterval(refreshStats, 2000);
setInterval(refreshUsage, 10000);
connect();
