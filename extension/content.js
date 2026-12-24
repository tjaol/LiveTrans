// LiveTrans content script：按整句（块级元素内的行内内容）收集 → 机翻 → 写回 → LLM 修正覆盖。
// 一段内的链接、加粗等行内元素用占位标签 <a i=N>…</a> 送去翻译，译文按标签分回原来的文本节点：
// 只改文本节点的内容，从不移动 / 新增 / 删除 DOM 节点，链接照样能点，React 等框架不受影响。
// 所有网络请求经 background 转发给本地 Python 服务。
(() => {
  'use strict';
  if (window.__livetrans) return;
  window.__livetrans = true;

  // ---------- 分类 ----------
  const BLOCK_TAGS = new Set(
    ('ADDRESS ARTICLE ASIDE BLOCKQUOTE BODY BUTTON CAPTION CENTER DD DETAILS DIALOG DIV DL DT FIELDSET ' +
      'FIGCAPTION FIGURE FOOTER FORM H1 H2 H3 H4 H5 H6 HEADER HGROUP HR LEGEND LI MAIN MENU NAV OL P ' +
      'SECTION SUMMARY TABLE TBODY TD TFOOT TH THEAD TR UL').split(' '),
  );
  const BLOCK_SEL = [...BLOCK_TAGS].map((t) => t.toLowerCase()).join(',');
  // 整个跳过（也是句子边界）
  const SKIP_TAGS = new Set(
    'SCRIPT STYLE NOSCRIPT TEMPLATE PRE TEXTAREA SELECT OPTION IFRAME OBJECT CANVAS VIDEO AUDIO HEAD TITLE LIVETRANS-TIP'.split(' '),
  );
  // 行内但不翻译：原样留在句中，占位 <x i=N>
  const OPAQUE_TAGS = new Set('CODE KBD SAMP VAR IMG SVG MATH BR WBR INPUT PICTURE'.split(' '));
  const NOVERIFY_SEL =
    'nav,header,footer,button,label,[role="button"],[role="navigation"],[role="menu"],[role="menuitem"],[role="tab"]';
  const URLISH = /^(?:https?:\/\/|www\.)\S+$|^[\w.+-]+@[\w-]+\.[\w.]+$|^[\w-]+(?:\.[\w-]+)+\/\S*$/i;
  const HAS_LETTER = /\p{L}/u;
  const MT_CHUNK = 60;
  const MAX_SEGMENT = 4000; // 超长的段退回逐节点
  const MAX_REWRITES = 5; // 同一容器被页面反复改回超过此次数就放弃，防死循环

  const tagOf = (el) => el.nodeName.toUpperCase();
  const isNoTranslate = (el) => el.getAttribute?.('translate') === 'no' || el.classList?.contains('notranslate');
  const shadowOf = (el) =>
    el.shadowRoot || (el.localName?.includes('-') ? chrome.dom?.openOrClosedShadowRoot?.(el) ?? null : null);

  // 不用 <code>、只靠等宽字体标出来的代码（PDF 转网页、部分博客常见：<span class="s13">main.bicep</span>）。
  // 只看行内元素，并且要比外面的字体"更等宽"：整站都用等宽字体时不算代码。
  const MONO_FONT = /monospace|mono|consolas|courier|menlo|monaco|source code|fira code|jetbrains|inconsolata/i;
  const monoCache = new WeakMap();
  function isCodeFont(el) {
    let v = monoCache.get(el);
    if (v === undefined) {
      const font = getComputedStyle(el).fontFamily;
      const parent = el.parentElement;
      v = MONO_FONT.test(font) && !(parent && MONO_FONT.test(getComputedStyle(parent).fontFamily));
      monoCache.set(el, v);
    }
    return v;
  }

  // ---------- 状态 ----------
  let state = new WeakMap(); // Text -> {seg, src, shown}
  const segsOfContainer = new WeakMap(); // 容器 -> Set<seg>
  let tracked = new Set(); // 所有 seg
  const entries = new Map(); // key -> {status, mt, fixed, verify, segs:Set<seg>, block}
  const blockPending = new Map(); // 观察中的元素 -> seg[]
  const blockIds = new WeakMap();
  const rewrites = new WeakMap();
  const observedRoots = new WeakSet(); // 已挂 MutationObserver 的 shadow root
  const styledRoots = new WeakSet();
  let nextBlockId = 1;
  let queue = [];
  let cfg = null;
  let detected = '';
  let running = false;
  let showOriginal = false;
  let held = false; // 从浏览器缓存恢复页面、核对设置期间暂停发送
  let generation = 0;
  let flushTimer = 0;
  let mutTimer = 0;
  let mtFailures = 0;
  const mutPending = new Set();

  const io = new IntersectionObserver(onIntersect, { rootMargin: '100% 0px' });
  const mo = new MutationObserver(onMutations);
  const MO_OPTS = { childList: true, subtree: true, characterData: true };

  // ---------- 通信 ----------
  function api(path, body) {
    return new Promise((resolve) => {
      try {
        chrome.runtime.sendMessage({ type: 'api', path, body }, (res) => {
          resolve(chrome.runtime.lastError ? { ok: false, error: chrome.runtime.lastError.message } : res || { ok: false });
        });
      } catch (e) {
        resolve({ ok: false, error: String(e) }); // 扩展被重载后旧页面的 context 失效
      }
    });
  }

  function notify(msg) {
    try {
      chrome.runtime.sendMessage(msg, () => void chrome.runtime.lastError);
    } catch { /* ignore */ }
  }

  // 工具栏图标角标：本页是否正在显示译文
  const reportActive = () => notify({ type: 'badge', active: running && !showOriginal });

  // ---------- 文本工具 ----------
  const normalize = (s) => s.replace(/\s+/g, ' ').trim();
  const esc = (s) => s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
  const ENTITY = { amp: '&', lt: '<', gt: '>', quot: '"', apos: "'", nbsp: ' ', '#39': "'" };
  const decode = (s) =>
    s.replace(/&(#x[0-9a-f]+|#\d+|[a-z]+\d*);/gi, (m, e) => {
      if (e[0] === '#') {
        const n = e[1] === 'x' || e[1] === 'X' ? parseInt(e.slice(2), 16) : parseInt(e.slice(1), 10);
        return Number.isFinite(n) ? String.fromCodePoint(n) : m;
      }
      return ENTITY[e.toLowerCase()] ?? m;
    });
  const plainOf = (markup) => normalize(decode(markup.replace(/<[^>]+>/g, '')));

  // ---------- 语言 ----------
  const primary = (code) => (code || '').toLowerCase().split(/[-_]/)[0];

  async function detectPageLanguage() {
    const sample = (document.body?.innerText || '').slice(0, 3000);
    try {
      const r = await chrome.i18n.detectLanguage(sample);
      const top = r?.languages?.[0];
      if (top && top.language !== 'und' && (r.isReliable || top.percentage >= 60)) return top.language;
    } catch { /* 旧版浏览器 */ }
    return document.documentElement.lang || '';
  }

  function alreadyTarget(text) {
    const t = cfg.target_lang.toLowerCase();
    const letters = (text.match(/\p{L}/gu) || []).length;
    if (!letters) return true;
    const ratio = (re) => (text.match(re) || []).length / letters;
    const hasKana = /[぀-ヿ]/.test(text);
    if (t.startsWith('zh')) return !hasKana && !/[가-힯]/.test(text) && ratio(/\p{Script=Han}/gu) > 0.5;
    if (t.startsWith('ja')) return hasKana && ratio(/[぀-ヿ\p{Script=Han}]/gu) > 0.5;
    if (t.startsWith('ko')) return ratio(/\p{Script=Hangul}/gu) > 0.5;
    if (t === 'ru') return ratio(/\p{Script=Cyrillic}/gu) > 0.5;
    return false; // 拉丁字母语言交给服务端判断（same）
  }

  const translatable = (text) =>
    text.length >= 2 && HAS_LETTER.test(text) && !URLISH.test(text) && !alreadyTarget(text);

  // ---------- 分段 ----------
  function blockIdOf(el) {
    let id = blockIds.get(el);
    if (!id) blockIds.set(el, (id = nextBlockId++));
    return id;
  }

  // 元素在句子里的角色：skip 跳过 / block 句子边界并递归 / opaque 原样占位 / inline 可翻译的行内元素
  function roleOf(el, insideInline = false) {
    const tag = tagOf(el);
    if (SKIP_TAGS.has(tag) || el.isContentEditable) return 'skip';
    if (isNoTranslate(el)) return BLOCK_TAGS.has(tag) || (!insideInline && el.querySelector(BLOCK_SEL)) ? 'skip' : 'opaque';
    if (shadowOf(el)) return insideInline ? 'opaque' : 'block';
    if (BLOCK_TAGS.has(tag)) return 'block';
    if (OPAQUE_TAGS.has(tag)) return 'opaque';
    if (!insideInline && el.querySelector(BLOCK_SEL)) return 'block'; // 例如 <a> 里包着 <div> 的卡片
    if (isCodeFont(el)) return 'opaque';
    return 'inline';
  }

  // 收集 root 下所有“段”（连续的行内内容），已登记过的文本节点不重复登记
  function scan(root) {
    if (root.nodeType === 3) root = root.parentNode;
    if (!root) return;
    if (root.nodeType === 1) {
      if (root.closest?.('script,style,noscript,template,pre,textarea,[translate="no"],.notranslate')) return;
      if (root.isContentEditable) return;
      // 新增节点落在某个行内元素里：从所属的块开始收集，才能拼成整句
      if (roleOf(root) !== 'block' && root.parentNode) {
        let p = root;
        while (p.parentElement && roleOf(p) !== 'block') p = p.parentElement;
        root = roleOf(p) === 'block' || !p.parentNode ? p : p.parentNode; // shadow root 顶层的行内元素 → 用 shadow root
      }
    }
    collect(root);
  }

  function collect(container) {
    let run = [];
    const flush = () => {
      if (run.length) registerRun(container, run);
      run = [];
    };
    for (const child of container.childNodes) {
      if (child.nodeType === 3) {
        run.push(child);
      } else if (child.nodeType === 1) {
        const role = roleOf(child);
        if (role === 'skip') {
          flush();
        } else if (role === 'block') {
          flush();
          collect(child);
          const sr = shadowOf(child);
          if (sr) attachShadow(sr);
        } else {
          run.push(child);
          if (role === 'opaque') {
            const sr = shadowOf(child);
            if (sr) attachShadow(sr);
          }
        }
      }
    }
    flush();
  }

  function attachShadow(sr) {
    if (!observedRoots.has(sr)) {
      observedRoots.add(sr);
      if (running) mo.observe(sr, MO_OPTS);
    }
    if (!styledRoots.has(sr) && cfg?.mark_fixed) {
      styledRoots.add(sr);
      const st = document.createElement('style');
      st.textContent = '[data-llm-fixed]{text-decoration:underline dotted rgba(80,120,220,.75);text-underline-offset:3px}';
      sr.appendChild(st);
    }
    collect(sr);
  }

  // 把一串行内节点变成段：markup（带占位标签）+ 文本槽 + 用于回填的结构树
  function buildSegment(container, nodes) {
    const slots = [];
    const els = [];
    let markup = '';
    const walk = (node, insideInline) => {
      if (node.nodeType === 3) {
        if (state.has(node)) return false;
        slots.push(node);
        markup += esc(node.nodeValue.replace(/\s+/g, ' '));
        return { text: node };
      }
      if (node.nodeType !== 1) return null;
      const role = roleOf(node, insideInline);
      if (role === 'skip') return null;
      const id = els.length;
      els.push(node);
      if (role === 'opaque' || role === 'block') {
        const t = normalize(node.textContent || '').slice(0, 80);
        markup += `<x i=${id}>${t ? `<span translate="no">${esc(t)}</span>` : ''}</x>`;
        return { id, el: node, opaque: true, kids: [] };
      }
      markup += `<a i=${id}>`;
      const kids = [];
      for (const c of node.childNodes) {
        const k = walk(c, true);
        if (k === false) return false;
        if (k) kids.push(k);
      }
      markup += '</a>';
      return { id, el: node, kids };
    };
    const kids = [];
    for (const n of nodes) {
      const k = walk(n, false);
      if (k === false) return null; // 有节点已属于别的段
      if (k) kids.push(k);
    }
    const plain = normalize(slots.map((s) => s.nodeValue).join(''));
    if (!slots.length || !translatable(plain)) return null;
    const host = container.nodeType === 11 ? container.host : container; // shadow root → 宿主元素
    return {
      key: markup.trim(),
      plain,
      slots,
      tree: { kids },
      container,
      host,
      single: slots.length === 1 && els.length === 0,
      block: blockIdOf(host),
      verify: !host.closest(NOVERIFY_SEL),
      maps: new Map(),
    };
  }

  function singleSegment(container, node) {
    const plain = normalize(node.nodeValue);
    if (state.has(node) || !translatable(plain)) return null;
    const host = container.nodeType === 11 ? container.host : container;
    return {
      key: esc(node.nodeValue.replace(/\s+/g, ' ')).trim(),
      plain,
      slots: [node],
      tree: { kids: [{ text: node }] },
      container,
      host,
      single: true,
      block: blockIdOf(host),
      verify: !(node.parentElement || host).closest(NOVERIFY_SEL),
      maps: new Map(),
    };
  }

  function registerRun(container, nodes) {
    const host = container.nodeType === 11 ? container.host : container;
    if ((rewrites.get(host) || 0) > MAX_REWRITES) return;
    let seg = buildSegment(container, nodes);
    if (seg && seg.key.length > MAX_SEGMENT) {
      // 超长：逐节点
      const slots = seg.slots;
      seg = null;
      for (const s of slots) addSegment(singleSegment(container, s));
      return;
    }
    addSegment(seg);
  }

  function addSegment(seg, enqueueNow = false) {
    if (!seg) return;
    for (const s of seg.slots) state.set(s, { seg, src: s.nodeValue, shown: s.nodeValue });
    tracked.add(seg);
    let set = segsOfContainer.get(seg.container);
    if (!set) segsOfContainer.set(seg.container, (set = new Set()));
    set.add(seg);
    if (enqueueNow) {
      queue.push(seg);
      scheduleFlush();
      return;
    }
    let list = blockPending.get(seg.host);
    if (!list) {
      blockPending.set(seg.host, (list = []));
      io.observe(seg.host); // 进入视口（含预加载一屏）才翻译
    }
    list.push(seg);
  }

  // 段失效：页面改了它的内容。还原仍是我们写的文本节点，清掉状态，之后重新收集
  function dropSegment(seg, restore = true) {
    if (seg.dead) return;
    seg.dead = true;
    for (const s of seg.slots) {
      const st = state.get(s);
      if (st?.seg !== seg) continue;
      if (restore && s.nodeValue === st.shown && st.shown !== st.src) {
        st.shown = st.src;
        s.nodeValue = st.src;
      }
      state.delete(s);
    }
    tracked.delete(seg);
    segsOfContainer.get(seg.container)?.delete(seg);
    if (seg.host.hasAttribute?.('data-llm-fixed')) unmark(seg.host);
  }

  // 整句回填失败（译文改变了链接顺序、丢了标签等）：拆成逐节点翻译
  function splitSegment(seg) {
    if (seg.single || seg.dead) return;
    const slots = seg.slots;
    dropSegment(seg);
    for (const s of slots) {
      if (!s.isConnected) continue;
      const one = singleSegment(seg.container, s);
      if (one) one.fromSplit = true; // 拆开的碎片单独机翻质量差：不论长短都送 LLM，同段的碎片一起校对，互为上下文
      addSegment(one, true);
    }
  }

  // ---------- 视口 ----------
  function onIntersect(list) {
    for (const e of list) {
      if (!e.isIntersecting) continue;
      const segs = blockPending.get(e.target);
      io.unobserve(e.target);
      blockPending.delete(e.target);
      if (segs) for (const seg of segs) if (!seg.dead) queue.push(seg);
    }
    scheduleFlush();
  }

  function scheduleFlush() {
    if (queue.length && !flushTimer) flushTimer = setTimeout(flush, 30);
  }

  // ---------- 翻译 ----------
  function flush() {
    flushTimer = 0;
    if (!running || showOriginal || held) return; // 显示原文期间不发请求（省 token），切回译文时再处理队列
    const segs = queue;
    queue = [];
    const fresh = [];
    for (const seg of segs) {
      if (seg.dead || !seg.host.isConnected) continue;
      let en = entries.get(seg.key);
      if (!en) {
        en = { status: 'new', mt: null, fixed: null, verify: false, segs: new Set(), block: seg.block };
        entries.set(seg.key, en);
        fresh.push(seg.key);
      }
      if (seg.verify) en.verify = true;
      if (en.status !== 'done') en.segs.add(seg);
      render(seg);
    }
    for (let i = 0; i < fresh.length; i += MT_CHUNK) requestMT(fresh.slice(i, i + MT_CHUNK));
  }

  async function requestMT(keys) {
    const gen = generation;
    for (const k of keys) entries.get(k).status = 'pending';
    const items = keys.map((k) => ({ text: k, verify: entries.get(k).verify }));
    const res = await api('/api/mt', { items, target: cfg.target_lang });
    if (gen !== generation) return;
    if (!res.ok) return keys.forEach(failKey);
    mtFailures = 0;
    const toVerify = [];
    res.data.results.forEach((r, i) => {
      const k = keys[i];
      const en = entries.get(k);
      if (!en) return;
      if (r.mt == null) return failKey(k);
      en.mt = r.same ? null : r.mt;
      en.fixed = r.fixed || null;
      if (en.fixed) en.checked = true;
      const force = !r.verify && !r.same && !r.fixed && cfg.llm_enabled && [...en.segs].some((s) => s.fromSplit && s.verify);
      const go = r.verify || force;
      en.status = go ? 'verifying' : 'done';
      for (const seg of en.segs) render(seg);
      if (go) toVerify.push(k);
      else en.segs.clear();
    });
    if (toVerify.length) requestVerify(toVerify);
  }

  async function requestVerify(keys) {
    const gen = generation;
    const items = keys.map((k) => ({ text: k, mt: entries.get(k).mt, block: entries.get(k).block }));
    const res = await api('/api/verify', { items, target: cfg.target_lang });
    if (gen !== generation) return;
    const fixes = res.ok ? res.data.fixes : [];
    for (const { i, fixed } of fixes) {
      const en = entries.get(keys[i]);
      if (en) en.fixed = fixed;
    }
    const ok = res.ok && !res.data.failed;
    for (const k of keys) {
      const en = entries.get(k);
      if (!en) continue;
      if (en.fixed) for (const seg of en.segs) render(seg);
      if (ok) en.checked = true;
      en.status = 'done';
      en.segs.clear();
    }
  }

  // 选中译文后按 Ctrl：把选区所在段落里还没经过 LLM 校对的句子送去校对（已校对过的由服务端缓存直接返回，不花 token）
  async function checkSelection(segs, token, label) {
    if (!cfg?.llm_enabled || showOriginal) return;
    const selKeys = new Set(segs.map((s) => s.key));
    const sel = [...selKeys].map((k) => entries.get(k)).filter((en) => en?.mt);
    if (!sel.length) return;
    if (sel.some((en) => en.status !== 'done')) return setTipLabel(token, `${label} · LLM 校对中…`);
    if (sel.every((en) => en.checked)) {
      return setTipLabel(token, `${label} · ${sel.some((en) => en.fixed) ? '已由 LLM 修正' : 'LLM 已校对'}`);
    }
    // 同一段落里的其他句子一起送，给 LLM 上下文
    const hosts = new Set(segs.map((s) => s.host));
    const keys = [];
    for (const seg of tracked) {
      if (seg.dead || !hosts.has(seg.host) || keys.includes(seg.key)) continue;
      const en = entries.get(seg.key);
      if (en?.mt && en.status === 'done' && !en.checked) keys.push(seg.key);
    }
    const todo = keys.slice(0, 30);
    for (const k of selKeys) if (!todo.includes(k) && entries.get(k)?.mt && !entries.get(k).checked) todo.push(k);
    setTipLabel(token, `${label} · LLM 校对中…`);
    const gen = generation;
    for (const k of todo) entries.get(k).status = 'verifying';
    const items = todo.map((k) => ({ text: k, mt: entries.get(k).mt, block: entries.get(k).block }));
    const res = await api('/api/verify', { items, target: cfg.target_lang });
    if (gen !== generation) return;
    const fixed = new Set();
    for (const { i, fixed: f } of res.ok ? res.data.fixes : []) {
      const en = entries.get(todo[i]);
      if (en) {
        en.fixed = f;
        fixed.add(todo[i]);
      }
    }
    const ok = res.ok && !res.data.failed;
    for (const k of todo) {
      const en = entries.get(k);
      if (!en) continue;
      en.status = 'done';
      if (ok) en.checked = true;
    }
    if (fixed.size) for (const seg of tracked) if (fixed.has(seg.key)) render(seg);
    const hit = [...selKeys].filter((k) => fixed.has(k)).length;
    if (!ok) setTipLabel(token, `${label} · LLM 校对失败：${res.error || res.data?.error || '稍后再试'}`);
    else if (hit) setTipLabel(token, `${label} · LLM 已修正 ${hit} 句，页面已更新`);
    else setTipLabel(token, `${label} · LLM 已校对${fixed.size ? `（同段修正 ${fixed.size} 句）` : '，未发现错误'}`);
  }

  function setTipLabel(token, label) {
    if (token === tipToken && tipLabel) tipLabel.textContent = label;
  }

  // 机翻失败：多节点的段先拆成逐节点再试；单节点的保留原文，稍后重试，连续失败 3 次就不再重试
  function failKey(k) {
    const en = entries.get(k);
    entries.delete(k);
    if (!en) return;
    const singles = [];
    for (const seg of en.segs) {
      if (!seg.single) splitSegment(seg);
      else singles.push(seg);
    }
    if (!singles.length) return;
    for (const seg of singles) dropSegment(seg, false);
    if (++mtFailures > 3) return;
    setTimeout(() => {
      if (!running) return;
      for (const seg of singles) {
        const s = seg.slots[0];
        if (s.isConnected) addSegment(singleSegment(seg.container, s), true);
      }
    }, 5000 * mtFailures);
  }

  // ---------- 回填 ----------
  // 把译文标记解析成树：{kids: [string | {id, kids}]}
  function parseMarkup(s) {
    const root = { kids: [] };
    const stack = [root];
    const re = /<(\/?)([ax])\b([^>]*)>/gi;
    let pos = 0;
    let m;
    const text = (t) => {
      t = decode(t.replace(/<[^>]*>/g, ''));
      if (t) stack[stack.length - 1].kids.push(t);
    };
    while ((m = re.exec(s))) {
      text(s.slice(pos, m.index));
      pos = re.lastIndex;
      if (m[1]) {
        if (stack.length === 1) return null;
        stack.pop();
      } else {
        const idm = /\bi\s*=\s*["']?(\d+)/.exec(m[3]);
        if (!idm) return null;
        const node = { id: Number(idm[1]), kids: [] };
        stack[stack.length - 1].kids.push(node);
        stack.push(node);
      }
    }
    text(s.slice(pos));
    return stack.length === 1 ? root : null;
  }

  // 按原结构把译文分配给各文本节点；行内元素顺序与原文不一致时返回 null（交给逐节点回退）
  function assign(orig, trans, out) {
    const oEls = orig.kids.filter((k) => !k.text);
    const tEls = trans.kids.filter((k) => typeof k !== 'string');
    if (oEls.length !== tEls.length || oEls.some((e, i) => e.id !== tEls[i].id)) return false;
    // 按元素切成若干“间隙”
    const oGaps = [[]];
    for (const k of orig.kids) k.text ? oGaps[oGaps.length - 1].push(k.text) : oGaps.push([]);
    const tGaps = [''];
    for (const k of trans.kids) typeof k === 'string' ? (tGaps[tGaps.length - 1] += k) : tGaps.push('');
    let carry = '';
    let lastSlot = null;
    const prepend = []; // [元素下标, 文字]：前面没有文本节点可放的文字，放进紧随其后的元素开头
    for (let g = 0; g < oGaps.length; g++) {
      const piece = carry + tGaps[g];
      carry = '';
      const nodes = oGaps[g];
      if (nodes.length) {
        out.set(nodes[0], piece);
        for (let j = 1; j < nodes.length; j++) out.set(nodes[j], '');
        lastSlot = nodes[nodes.length - 1];
      } else if (piece.trim()) {
        if (lastSlot) out.set(lastSlot, out.get(lastSlot) + piece); // 并到前一个文本节点
        else if (g < oEls.length && !oEls[g].opaque && firstText(oEls[g])) prepend.push([g, piece]);
        else carry = piece; // 并到后面
      }
    }
    for (let i = 0; i < oEls.length; i++) {
      if (oEls[i].opaque) continue; // 不翻译的元素原样保留
      if (!assign(oEls[i], tEls[i], out)) return false;
    }
    for (const [i, piece] of prepend) {
      const t = firstText(oEls[i]);
      out.set(t, piece + (out.get(t) || ''));
    }
    if (carry.trim()) {
      const first = firstText(orig);
      if (!first) return false;
      out.set(first, carry + (out.get(first) || ''));
    }
    return true;
  }

  function firstText(node) {
    for (const k of node.kids) {
      if (k.text) return k.text;
      if (!k.opaque) {
        const t = firstText(k);
        if (t) return t;
      }
    }
    return null;
  }

  function mapFor(seg, translation) {
    if (seg.maps.has(translation)) return seg.maps.get(translation);
    let out = null;
    if (seg.single) {
      out = new Map([[seg.slots[0], plainOf(translation)]]);
    } else {
      const tree = parseMarkup(translation);
      const m = new Map();
      if (tree && assign(seg.tree, tree, m)) out = m;
    }
    if (out) {
      // 保留原段首尾的空白（与相邻文字的间隔）
      const first = seg.slots[0];
      const last = seg.slots[seg.slots.length - 1];
      const lead = state.get(first)?.src.match(/^\s*/)[0] || '';
      const trail = state.get(last)?.src.match(/\s*$/)[0] || '';
      if (out.has(first)) out.set(first, lead + out.get(first).trimStart());
      if (out.has(last)) out.set(last, (first === last ? out.get(last) : out.get(last).trimEnd()) + trail);
    }
    seg.maps.set(translation, out);
    return out;
  }

  function translationOf(seg) {
    const en = entries.get(seg.key);
    return en && (en.fixed || en.mt);
  }

  function write(seg, values) {
    for (const s of seg.slots) {
      const st = state.get(s);
      if (!st || st.seg !== seg) continue;
      const v = values ? values.get(s) ?? st.src : st.src;
      st.shown = v;
      if (s.nodeValue !== v) s.nodeValue = v;
    }
  }

  function render(seg) {
    if (seg.dead) return;
    const en = entries.get(seg.key);
    const tr = translationOf(seg);
    if (showOriginal || !tr) return write(seg, null);
    let map = mapFor(seg, tr);
    if (!map && en.fixed && en.mt) map = mapFor(seg, en.mt); // 修正版回填不了就用机翻
    if (!map) return splitSegment(seg);
    write(seg, map);
    if (en.fixed && cfg.mark_fixed) markFixed(seg, en);
  }

  function markFixed(seg, en) {
    const el = seg.host;
    if (!el || el.hasAttribute('data-llm-fixed')) return;
    el.setAttribute('data-llm-fixed', '');
    if (!el.hasAttribute('title')) {
      el.setAttribute('title', `原文：${seg.plain}\n机翻：${plainOf(en.mt)}`);
      el.setAttribute('data-lt-title', '');
    }
  }

  function unmark(el) {
    el.removeAttribute('data-llm-fixed');
    if (el.hasAttribute('data-lt-title')) el.removeAttribute('title');
    el.removeAttribute('data-lt-title');
  }

  function setOriginal(v) {
    showOriginal = v;
    document.documentElement.classList.toggle('livetrans-original', v);
    for (const seg of tracked) {
      if (seg.host.isConnected) render(seg);
      else tracked.delete(seg);
    }
    if (!v) scheduleFlush();
    reportActive();
  }

  // 恢复原文并清空所有翻译状态（切换目标语言用）
  function reset() {
    generation++;
    hideTip();
    for (const seg of [...tracked]) dropSegment(seg);
    for (const el of document.querySelectorAll('[data-llm-fixed]')) unmark(el);
    io.disconnect();
    blockPending.clear();
    entries.clear();
    tracked = new Set();
    queue = [];
    state = new WeakMap();
    mtFailures = 0;
    showOriginal = false;
    document.documentElement.classList.remove('livetrans-original');
  }

  // ---------- 动态内容 ----------
  function onMutations(records) {
    for (const r of records) {
      if (r.type === 'characterData') {
        const t = r.target;
        const st = state.get(t);
        if (st && t.nodeValue === st.shown) continue; // 自己写的
        if (st) {
          // 页面改了已翻译的文字：整段失效，按新内容重新收集
          const host = st.seg.host;
          rewrites.set(host, (rewrites.get(host) || 0) + 1);
          dropSegment(st.seg);
        }
        mutPending.add(t);
      } else {
        let added = false;
        for (const n of r.addedNodes) {
          if (n.nodeType === 1 || n.nodeType === 3) {
            if (n.nodeType === 1 && tagOf(n) === 'LIVETRANS-TIP') continue;
            mutPending.add(n);
            added = true;
          }
        }
        // 行内内容变了（例如往句子里插了一个链接）：所在段整段重建
        if (added) {
          for (const seg of segsOfContainer.get(r.target) || []) dropSegment(seg);
          const own = r.target.nodeType === 1 && ownerSegment(r.target);
          if (own) dropSegment(own);
        }
      }
    }
    if (mutPending.size && !mutTimer) mutTimer = setTimeout(processMutations, 250);
  }

  // 元素是否是某个段里的行内元素
  function ownerSegment(el) {
    const w = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
    const t = w.nextNode();
    const st = t && state.get(t);
    return st && st.seg.slots.includes(t) && st.seg.host !== el && st.seg.host.contains(el) ? st.seg : null;
  }

  function processMutations() {
    mutTimer = 0;
    const nodes = [...mutPending];
    mutPending.clear();
    if (!running) return;
    for (const n of nodes) if (n.isConnected) scan(n);
    for (const el of blockPending.keys()) {
      if (!el.isConnected) {
        io.unobserve(el);
        blockPending.delete(el);
      }
    }
    if (tracked.size > 5000) for (const seg of tracked) if (!seg.host.isConnected) tracked.delete(seg);
  }

  // ---------- 浮层 ----------
  let tipHost = null;
  let tipLabel = null;
  let tipText = null;
  let tipToken = 0; // 浮层被关闭或替换后，丢弃迟到的翻译结果

  function selectionInfo() {
    const sel = getSelection();
    if (!sel || sel.isCollapsed || !sel.rangeCount) return null;
    const range = sel.getRangeAt(0);
    const root = range.commonAncestorContainer;
    const segs = [];
    const visit = (n) => {
      const st = state.get(n);
      if (st && !segs.includes(st.seg)) segs.push(st.seg);
    };
    if (root.nodeType === 3) visit(root);
    else {
      const w = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
      for (let n = w.nextNode(); n; n = w.nextNode()) if (range.intersectsNode(n)) visit(n);
    }
    let text = '';
    let any = false;
    segs.forEach((seg, i) => {
      const tr = translationOf(seg);
      if (tr) any = true;
      if (i) text += seg.host === segs[i - 1].host ? ' ' : '\n'; // 同一段落里的碎片接成一行
      text += showOriginal ? (tr ? plainOf(tr) : seg.plain) : seg.plain;
    });
    if (!any) return null;
    return { text, rect: range.getBoundingClientRect(), segs };
  }

  function ensureTip() {
    if (tipHost) return;
    tipHost = document.createElement('livetrans-tip');
    tipHost.style.cssText = 'all:initial;position:fixed;z-index:2147483647;left:0;top:0;';
    const root = tipHost.attachShadow({ mode: 'closed' });
    root.innerHTML = `<style>
      .box{box-sizing:border-box;max-width:min(480px,90vw);max-height:40vh;overflow:auto;padding:8px 12px;
        background:#fff;color:#1d2129;border:1px solid #d6dae1;border-radius:8px;box-shadow:0 6px 24px rgba(0,0,0,.18);
        font:14px/1.55 system-ui,"Microsoft YaHei",sans-serif;white-space:pre-wrap;user-select:text;cursor:text}
      .label{font-size:11px;color:#6b7280;margin-bottom:2px;user-select:none}
      @media (prefers-color-scheme:dark){.box{background:#24262b;color:#e4e6ea;border-color:#3a3d44}.label{color:#9aa0aa}}
    </style><div class="box"><div class="label"></div><div class="text"></div></div>`;
    tipLabel = root.querySelector('.label');
    tipText = root.querySelector('.text');
  }

  function openTip(label, text, rect) {
    ensureTip();
    tipLabel.textContent = label;
    tipText.textContent = text;
    // 挂在 <html> 下而不是 <body>，不触发自己的 MutationObserver
    if (!tipHost.isConnected) document.documentElement.appendChild(tipHost);
    const box = tipHost.getBoundingClientRect();
    let top = rect.bottom + 8;
    if (top + box.height > innerHeight - 8) top = Math.max(8, rect.top - box.height - 8);
    const left = Math.min(Math.max(8, rect.left), innerWidth - box.width - 8);
    tipHost.style.left = `${left}px`;
    tipHost.style.top = `${top}px`;
  }

  function hideTip() {
    tipToken++;
    tipHost?.remove();
  }

  // 单按 Ctrl：选区里有已翻译的文字 → 显示原文（原文模式下显示译文）；否则 → 翻译选中的文字
  function onCtrlTap() {
    const info = running ? selectionInfo() : null;
    if (info) {
      const token = ++tipToken;
      const label = showOriginal ? '译文' : '原文';
      openTip(label, info.text, info.rect);
      checkSelection(info.segs, token, label);
      return;
    }
    translateSelection();
  }

  async function translateSelection() {
    const sel = getSelection();
    if (!sel || sel.isCollapsed || !sel.rangeCount) return;
    const text = normalize(sel.toString()).slice(0, 5000);
    if (!HAS_LETTER.test(text)) return;
    const rect = sel.getRangeAt(0).getBoundingClientRect();
    const token = ++tipToken;
    if (!(await loadConfig())) return openTip('LiveTrans', NOT_RUNNING, rect);
    if (alreadyTarget(text)) return; // 选中的已是目标语言，不打扰
    openTip('译文', '翻译中…', rect);
    const key = esc(text);
    const res = await api('/api/mt', { items: [{ text: key, verify: true }], target: cfg.target_lang });
    if (token !== tipToken) return;
    const r = res.ok ? res.data.results[0] : null;
    if (!r || r.mt == null) return openTip('译文', `翻译失败：${res.error || '所有机翻来源都不可用，稍后再试'}`, rect);
    if (r.same) return openTip('译文', '（已是目标语言）', rect);
    openTip(r.verify ? '译文 · LLM 校对中…' : '译文', plainOf(r.fixed || r.mt), rect);
    if (!r.verify) return;
    const v = await api('/api/verify', { items: [{ text: key, mt: r.mt, block: 0 }], target: cfg.target_lang });
    if (token !== tipToken) return;
    const fixed = v.ok ? v.data.fixes[0]?.fixed : null;
    openTip(fixed ? '译文 · 已由 LLM 修正' : v.ok && !v.data.failed ? '译文 · LLM 已校对' : '译文', plainOf(fixed || r.mt), rect);
  }

  // ---------- 开关 ----------
  function tabMode(enabled) {
    return new Promise((resolve) => {
      try {
        chrome.runtime.sendMessage({ type: 'tabMode', enabled }, (r) => resolve(chrome.runtime.lastError ? false : !!r));
      } catch {
        resolve(false);
      }
    });
  }

  const NOT_RUNNING = /^mac/i.test(navigator.userAgentData?.platform || navigator.platform || '')
    ? '本地服务没有运行：在“终端”里运行 server/start.sh 启动（运行 server/autostart-on.sh 可设为登录后自动在后台启动）'
    : '本地服务没有运行：双击 server\\start.bat 启动（运行 autostart-on.bat 可设为开机自动在后台启动）';

  async function translateOn() {
    if (!(await loadConfig())) {
      tipToken++;
      openTip('LiveTrans', NOT_RUNNING, { left: innerWidth - 500, top: 8, bottom: 8 });
      return;
    }
    if (!running) start();
    else if (showOriginal) setOriginal(false);
    tabMode(true);
  }

  function translateOff() {
    if (running && !showOriginal) setOriginal(true);
    tabMode(false);
  }

  let lastToggle = 0;

  function toggleShortcut() {
    // background 的 chrome.commands 和这里的按键监听可能同时触发，去重
    const now = Date.now();
    if (now - lastToggle < 400) return;
    lastToggle = now;
    if (!running || showOriginal) translateOn();
    else translateOff();
  }

  // 只认用户真按的键（isTrusted）：网页脚本能伪造键盘事件，不能让它替用户触发翻译
  addEventListener('keydown', (e) => {
    if (!e.isTrusted) return;
    if (e.key === 'Escape') hideTip();
    if (e.ctrlKey && e.shiftKey && !e.altKey && e.code === 'Space') {
      e.preventDefault();
      e.stopPropagation();
      toggleShortcut();
    }
  }, true);

  if (window.__livetransKeys) window.__livetransKeys.onCtrlTap = onCtrlTap; // 单按 Ctrl 的判断在 keys.js

  addEventListener('mousedown', (e) => {
    if (tipHost?.isConnected && !e.composedPath().includes(tipHost)) hideTip();
  }, true);
  addEventListener('scroll', hideTip, { capture: true, passive: true });

  // ---------- 启动 ----------
  const siteListed = () => livetransSites.includes(cfg.sites, location.hostname);
  const siteBlocked = () => cfg.site_mode !== 'whitelist' && siteListed();
  const siteAllowed = () => (cfg.site_mode === 'whitelist' ? siteListed() : !siteListed());

  function start() {
    if (running || !document.body) return;
    running = true;
    document.documentElement.classList.toggle('livetrans-nomark', !cfg.mark_fixed);
    mo.observe(document.body, MO_OPTS);
    collect(document.body);
    reportActive();
  }

  async function loadConfig() {
    if (cfg) return true;
    const res = await api('/api/config', {});
    if (res.ok) cfg = res.data;
    return !!cfg;
  }

  const status = () => ({ running, showOriginal, connected: !!cfg, detected, target: cfg?.target_lang || '' });

  // 按“后退”回到浏览器缓存里的旧页面：离开期间可能已关掉翻译、或把本站加进了黑名单，核对过才继续
  addEventListener('pageshow', async (e) => {
    if (!e.persisted || !e.isTrusted || !running || showOriginal) return;
    held = true;
    const inTabMode = await tabMode();
    const res = await api('/api/config', {});
    if (res.ok) {
      const { sites, site_mode, auto_translate } = res.data;
      Object.assign(cfg, { sites, site_mode, auto_translate });
    }
    held = false;
    if (showOriginal) return;
    if ((inTabMode && !siteBlocked()) || (cfg.auto_translate && siteAllowed())) {
      scheduleFlush();
      reportActive();
    } else setOriginal(true);
  });

  chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
    (async () => {
      if (msg.type === 'toggle') {
        toggleShortcut();
      } else if (msg.type === 'translate') {
        await translateOn();
      } else if (msg.type === 'setTarget') {
        if (await loadConfig()) {
          const wasRunning = running;
          cfg.target_lang = msg.lang;
          if (wasRunning) {
            reset();
            collect(document.body); // 用新目标语言重新收集
            reportActive();
          } else start();
        }
      }
      sendResponse(status());
    })();
    return true;
  });

  (async () => {
    // 浏览器预加载的页面：等用户真的打开再决定要不要翻译
    if (document.prerendering) await new Promise((r) => document.addEventListener('prerenderingchange', r, { once: true }));
    detected = await detectPageLanguage();
    // 默认不翻译、不发任何请求；本标签页按过快捷键（翻译模式）或开启了全局自动翻译才开始
    // 黑名单里的站点（网银、邮箱等）在翻译模式下也不自动翻译，要用户在这一页上主动按快捷键
    if (await tabMode()) {
      if ((await loadConfig()) && !siteBlocked()) start();
      return;
    }
    reportActive();
    if (!(await loadConfig())) return; // 服务没开：什么也不做
    const sameLang = detected && primary(detected) === primary(cfg.target_lang);
    if (cfg.auto_translate && siteAllowed() && !sameLang) start();
  })();
})();
