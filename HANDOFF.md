# HANDOFF：网页实时翻译 + LLM 校验 浏览器插件

## 1. 目标

做一个 Chrome MV3 插件：网页先用机器翻译（Google Translate）立即显示译文，再由 LLM **只挑错并修正**，整个过程以**最少 token**为第一设计约束。

用户痛点：Google Translate 有明显错误（主要是词义选错、术语不一致），需要 LLM 校对一遍，但不想让 LLM 全文重译。

## 2. 已定决策（不要重新讨论）

- **先机翻、后校验**，LLM 只输出有错的行；全对时输出为 `0`。
- **LLM 后端统一走 OpenAI 兼容接口**（`POST {baseURL}/chat/completions`），一套客户端同时覆盖：
  - 本地 Ollama（默认）：`http://localhost:11434/v1`
  - OpenAI 或其他兼容服务：用户填 baseURL + API key
- **不做 ChatGPT OAuth**（没有面向第三方的官方流程，借用 Codex 登录属灰色用法）。
- 纯 TypeScript，无前端框架；构建用 esbuild 或 Vite，产物可直接"加载已解压的扩展程序"。

## 3. 待确认的假设（已按此默认，做成可配置）

| 项 | 默认值 | 说明 |
|---|---|---|
| 语言方向 | 自动检测 → 简体中文 | 用户未确认，设置页可改目标语言 |
| 本地模型 | `qwen2.5:3b` | 仅作占位，型号做成设置项；用户未说明硬件 |
| 机翻来源 | Google `translate_a/single?client=gtx` | 非官方端点，可能限流，见 §5.1 |

## 4. 架构

```
content script                    background service worker
┌──────────────────────┐          ┌───────────────────────────┐
│ 收集文本节点          │          │ MT provider               │
│ 过滤 + 视口检测       │──批次──▶ │ 缓存查询 (IndexedDB)       │
│ 写回译文 / 修正       │◀─结果── │ LLM 校验 (OpenAI 兼容)     │
│ MutationObserver     │          │ 并发与队列控制             │
└──────────────────────┘          └───────────────────────────┘
```

所有网络请求都在 background 里发（content script 受页面 CSP 和 CORS 限制）。

### 建议目录

```
src/
  content/   collect.ts  filter.ts  render.ts  index.ts
  background/ index.ts  mt.ts  llm.ts  verify.ts  cache.ts  queue.ts
  options/   options.html  options.ts
  shared/    types.ts  settings.ts  hash.ts
manifest.json
README.md
```

## 5. 各模块要求

### 5.1 机翻层 `mt.ts`

- 定义接口 `MTProvider { translate(texts: string[], target: string): Promise<string[]> }`。
- 默认实现：`https://translate.googleapis.com/translate_a/single?client=gtx&sl=auto&tl={target}&dt=t&q=...`。
  - 非官方端点：加并发上限（建议 4）和 429 退避重试。
  - 一次请求一个句子最稳；如果合并多句，自己负责可靠拆分。
- 预留第二个实现的位置：Chrome 内置 `Translator` API（设备端），本期可只留接口不实现。

### 5.2 文本收集与过滤 `collect.ts` / `filter.ts`

- 翻译单元 = **文本节点**（不破坏 DOM 结构和事件绑定）。同一块级元素内的节点在批次里相邻，给 LLM 上下文。
- 只处理进入视口的块（`IntersectionObserver`，rootMargin 预加载约一屏）。
- 跳过：`script/style/code/pre/textarea/input/noscript/svg`、`contenteditable`、`translate="no"` / `.notranslate`、纯数字/符号/URL、已是目标语言的文本。
- `MutationObserver` 处理动态内容，必须忽略插件自己造成的变更（避免死循环）。

**不进 LLM、只机翻的句子**（省 token 的关键之一）：

- 原文少于 4 个词（英文）或少于 8 个字符
- 位于 `nav/header/footer/button/label` 内
- 命中缓存

### 5.3 LLM 校验 `verify.ts` / `llm.ts`

**请求格式**（不要用 JSON，按行文本最省）：

system（固定不变，利于前缀缓存）：

```
校对译文。仅输出有错的行，格式：编号|修正译文。无错输出0。不要解释。
```

user：

```
目标语言：简体中文
1 原文⇥机翻
2 原文⇥机翻
...
```

（`⇥` 用制表符 `\t`；原文和译文内的换行、制表符先替换为空格。）

**参数**：`temperature: 0`，`max_tokens` ≈ 本批机翻总长的 1.2 倍，`stream: false`。

**批次**：每批 10–20 行，或输入约 1500 字符封顶，先到为准。同一块的节点不要拆到两个批次。

**解析（小模型输出不可靠，必须防御）**：

- 逐行用 `^(\d+)\s*\|\s*(.+)$` 匹配，其他行一律忽略。
- 丢弃：编号不在本批内、修正与机翻完全相同、修正为空、长度超过机翻 3 倍或不足 1/3、修正与原文完全相同（模型把原文抄了回来）。
- 整体输出是 `0` 或没有任何合法行 → 视为全部通过。
- 请求失败或超时（默认 30s）→ 保留机翻，不重试超过 1 次，不阻塞页面。

**术语表**（可选功能，设置页维护"原文=译文"）：只把本批原文中实际出现的条目追加到 user 消息末尾，格式 `术语：a=甲; b=乙`。

### 5.4 缓存 `cache.ts`

- IndexedDB，键 = `hash(原文 + 目标语言)`，值 = `{ mt, fixed | null, verified: boolean, model, ts }`。
- 命中且 `verified` → 直接用 `fixed ?? mt`，机翻和 LLM 都不调。
- 命中但未校验 → 只跳过机翻。
- 容量上限（如 5 万条）按 `ts` 淘汰；设置页提供"清空缓存"。
- 页面内再加一层内存 Map 去重（同页重复句子只发一次）。

### 5.5 渲染 `render.ts`

- 机翻结果到达即替换文本节点内容；原文存在 `WeakMap<Text, {src, mt}>`。
- LLM 修正到达后再次替换，并给父元素加一个轻量标记（如 `data-llm-fixed` + 虚线下划线），悬停 title 显示"原文 / 机翻"。标记样式可在设置里关掉。
- 提供"恢复原文"开关（工具栏图标点击或快捷键切换）。

### 5.6 设置页 `options`

存 `chrome.storage.sync`（API key 存 `chrome.storage.local`）：

- 目标语言
- LLM：baseURL、model、API key（可空）、是否启用校验
- 批次大小、超时
- 术语表
- 站点黑/白名单、是否自动翻译
- 本次会话统计：校验句数、修正句数、输入/输出 token（取接口返回的 `usage`）——用来验证"省 token"是否成立

### 5.7 manifest

- `manifest_version: 3`
- `permissions`: `storage`, `activeTab`, `scripting`
- `host_permissions`: `https://translate.googleapis.com/*`, `http://localhost:11434/*`；用户自定义 baseURL 用 `optional_host_permissions` + 运行时 `chrome.permissions.request`
- content script 匹配 `<all_urls>`，`run_at: document_idle`

## 6. README 必须写明

- Ollama 需要允许扩展来源，否则返回 403：
  - macOS：`launchctl setenv OLLAMA_ORIGINS "chrome-extension://*"` 后重启 Ollama
  - Windows：系统环境变量 `OLLAMA_ORIGINS=chrome-extension://*` 后重启 Ollama
  - Linux：systemd unit 里加 `Environment="OLLAMA_ORIGINS=chrome-extension://*"`
- `ollama pull <模型>` 的步骤
- 如何加载已解压的扩展

## 7. 验收标准

1. 打开一篇英文长文，首屏机翻在 2s 内出现，滚动时增量翻译。
2. 校验结果异步覆盖机翻，页面不闪烁、不跳动，链接和按钮仍可点击。
3. 全对的批次，LLM 输出恰为 `0`（查统计：输出 token 远小于输入）。
4. 刷新同一页面：机翻和 LLM 请求数为 0（全部命中缓存）。
5. 关掉 Ollama：页面仍正常显示机翻，无报错弹窗，统计里记录失败数。
6. SPA 页面（如 GitHub、X）路由切换后新内容能被翻译，CPU 无持续占用。
7. `verify.ts` 的解析函数有单元测试，覆盖：`0`、正常行、带解释的啰嗦输出、越界编号、空修正、原样抄回。

## 8. 非目标（本期不做）

- ChatGPT OAuth / 订阅额度复用
- 让 LLM 直接全文翻译
- PDF、iframe 跨域内容、图片 OCR
- Firefox / Safari 适配
- 双语对照排版

## 9. 已知风险

- **gtx 端点非官方**：可能限流或变更，所以 MT 必须走接口抽象。
- **文本节点粒度**：句子被 `<a>/<b>` 切开时机翻质量下降。若实测影响大，第二期再改为"块级元素 + 占位符保留内联标签"。
- **小模型误改**：3–4B 模型可能把正确译文改坏。§5.3 的丢弃规则是第一道防线；统计里的"修正率"若超过约 30%，多半是模型在乱改，应在 README 提示换模型。

## 10. 建议实施顺序

1. 脚手架 + manifest + 设置存取
2. 收集/过滤 + 机翻 + 渲染（此时已是可用的纯机翻插件）
3. 缓存
4. LLM 校验 + 解析 + 单测
5. 设置页、统计、术语表
6. README，按 §7 逐条自测
