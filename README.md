# LiveTrans：网页实时翻译 + LLM 校验

网页先用 Google 机翻立即显示译文，再由 LLM **只挑错修正**（全对时 LLM 只输出 `0`），以最少 token 为第一设计约束。

```
Chrome 插件（extension/，薄 JS）                本地 Python 服务（server/）
  content.js  按整句收集（含 Shadow DOM）、──▶   机翻 mt.py（两个 Google 来源，限流自动切换）
              视口检测、写回译文          ◀──   缓存 cache.py（SQLite，LRU，按天用量）
  background  转发请求、图标角标                 校验 verify.py + llm.py
  options     设置 / 统计 / ChatGPT 登录            · OpenAI 兼容（Ollama / OpenAI / 其他）
                                                  · ChatGPT 订阅登录（非官方，可选）
```

插件本身不发任何外网请求；所有网络请求都由 `127.0.0.1:8765` 上的 Python 服务发出。

## 1. 启动本地服务

### Windows

需要 Python 3.11+。已经装过旧版本的，更新后在 server 目录运行一次 `.\.venv\Scripts\python -m pip install -r requirements.txt`（桌面翻译需要 Pillow 和 Windows OCR 组件）。

```powershell
cd server
.\start.bat
```

首次运行会建 `.venv` 并安装依赖（fastapi、uvicorn、httpx）。看到 `监听 http://127.0.0.1:8765` 即可。

- 数据目录：`%APPDATA%\LiveTrans`（设置 `settings.json`、缓存 `cache.sqlite3`、ChatGPT 令牌 `chatgpt_auth.json`、后台运行时的日志 `server.log`）
- 参数：`--port 8765`、`--home <目录>`、`--reset-pairing`（见 §5）
- 服务已在运行时再启动一次会直接提示"已经在运行"并退出，不会冲突
- **开机自启**（可选）：先运行过一次 `start.bat`，再双击 `server\autostart-on.bat`。它会在"启动"文件夹放一个快捷方式，登录时用 `pythonw` 在后台无窗口启动服务，并且立即在后台启动一次。不需要管理员权限，不改注册表。取消用 `autostart-off.bat`（已在运行的后台服务要到注销，或在任务管理器结束 `pythonw.exe` 才停）。
- 服务没开时，按快捷键或在弹窗、设置页里都会提示怎么启动

### macOS

需要 Python 3.11+（系统自带的 `python3` 太旧，用 [python.org](https://www.python.org/downloads/macos/) 的安装包或 `brew install python@3.13`）。桌面翻译暂时只有 Windows 版，Mac 上只有网页翻译。

**先把整个 LiveTrans 文件夹放到"桌面""文稿""下载"和 iCloud 云盘以外的地方**（例如 `~/LiveTrans`）：macOS 不允许后台服务读这几个文件夹，放在里面开机自启会起不来。

```sh
cd ~/LiveTrans/server
./start.sh
```

首次运行会建 `.venv` 并安装依赖。看到 `监听 http://127.0.0.1:8765` 即可，`Ctrl+C` 退出。

- 数据目录：`~/Library/Application Support/LiveTrans`（内容同上）
- 参数同 Windows，例如 `./start.sh --reset-pairing`
- **开机自启**（可选）：先运行过一次 `./start.sh`（之后 `Ctrl+C` 关掉），再运行 `./autostart-on.sh`。它在 `~/Library/LaunchAgents` 放一个 launchd 配置，登录时在后台启动服务（意外退出会自动重启），并且立即启动一次。不需要管理员权限。日志在数据目录的 `server.log`。取消用 `./autostart-off.sh`，会同时停掉后台服务
- 换了文件夹位置要重新运行一次 `./start.sh` 和 `./autostart-on.sh`

## 2. 加载扩展

Windows 和 Mac 用同一个 `extension/` 文件夹。

1. Chrome 打开 `chrome://extensions`，右上角打开"开发者模式"
2. "加载已解压的扩展程序" → 选择 `extension/` 文件夹
3. 点工具栏的 LiveTrans 图标 → "设置与统计"，确认显示"已连接"

Edge 同理（`edge://extensions`）。

使用：
- 源语言自动检测；目标语言在工具栏弹窗的"翻译为"里选（默认简体中文），切换后当前页立即重翻
- **默认不翻译**（省 token）：网页打开后什么请求都不发
- 下面说的 Ctrl 在 Mac 上是 **Control** 键（⌃，不是 Command）
- **Ctrl+Shift+Space**（或弹窗里"翻译本页"）：当前标签页进入翻译模式，**之后在这个标签页打开的网页也自动翻译**；再按一次切回原文，并退出翻译模式。显示原文期间暂停一切请求，滚动出来的新内容等切回译文再翻。快捷键可在 `chrome://extensions/shortcuts` 修改
- 想所有网页都自动翻译，可在设置里打开"自动翻译"（配合黑 / 白名单）；页面本身已是目标语言则不会自动翻译
- **黑名单**里的站点（如网银、邮箱）任何情况下都不自动翻译，标签页处于翻译模式时打开也一样；只有在那一页上主动按快捷键、点"翻译本页"或选词翻译才会发送文字
- **选中文字后单按一下 Ctrl**：选中的是**没翻译的**文字 → 浮层显示译文（开启 LLM 校验时会再校对一遍）；选中的是**已翻译的**文字 → 显示原文（原文模式下显示译文）。不用开启整页翻译，最省 token。点别处或按 Esc 关闭；Ctrl+C 等组合键不会触发
- 工具栏图标上的蓝色"译"角标表示当前标签页正在显示译文
- 按整句翻译：句子里的链接、加粗等不会把句子切碎，译文按位置分回原来的文字，链接照样能点。万一译文改变了链接顺序，这一句会自动退回逐段翻译
- 设置里的**不翻译的词**（默认含 Hugging Face、GitHub 等）和**术语表**（`原文=译文`）在机翻阶段就生效，不会出现"抱脸"这类直译。术语表的词送机翻时换成无意义的占位符、译完再换回译名，所以短标题里的缩写（如 `LLM=大语言模型`）也不会被误读成"法学硕士"
- 代码保留原文：`<code>`、`<kbd>` 等，以及只用等宽字体（Consolas、Menlo、… monospace）标出来的行内文字都不翻译（整页都是等宽字体的网站不算）；没有任何标记的文件名（`main.bicep`）、`camelCase`、`snake_case`、`--参数`、`函数()`、`os.path.join` 这类也在机翻阶段原样保留
- 也能翻译网页组件 Shadow DOM 里的文字
- LLM 修正过的文字有蓝色虚线下划线，悬停显示原文和机翻（可在设置关掉）
- 扩展装上之前就打开的标签页，点开弹窗或按快捷键时会自动补注入，无需刷新

### 桌面翻译（Windows，浏览器以外的任何程序）

浏览器**不在前台**时（桌面、PDF 阅读器、聊天软件、IDE……），**按住 Ctrl+Shift+Space**：屏幕上的英文直接显示成中文，就像原文变了一样（取原文的背景色、文字颜色、字号、粗细，按原来的行位排）；**松开就恢复**。

- 快速按一下（或译文出来之前就松开）会保持显示，再按一次、按 Esc、点鼠标或滚轮关闭
- 翻译的是鼠标所在的那块显示器；挨在一起的几行按整段翻译，菜单项、按钮单独翻译
- 中文、中文句子里夹的英文关键字、代码样式的词不翻译
- 用 Windows 自带的 OCR 在本机识别文字（需要系统装了英文识别，一般默认就有），**只用机翻不送 LLM**；翻译过的内容走缓存，不用再等机翻
- 首批译文约 1～2 秒出来（满屏文字的 4K 屏；第一次见的内容再加机翻时间），其余的随后补上：普通文字先翻先显示，旁边有中文的要复查后再补，小字由第二遍放大识别补漏。等译文时再按一次不会取消
- 按了没有译文时，原因会写进 `%APPDATA%\LiveTrans\server.log`（只记数量和原因，不记屏幕内容）
- 已知限制：孤立的两字母词（如 "OK" 按钮）和特别小的字可能认不出来
- ⚠ 按下时屏幕上能看到的英文会发给 Google 翻译（平时不截屏）。不需要可在设置里关掉"桌面翻译"
- 前台是 Chrome / Edge 时这个快捷键照旧交给扩展（切换整页翻译）
- 限制：字太小、艺术字、花背景上的字可能识别错；独占全屏的游戏盖不上；以管理员身份运行的窗口在前台时可能收不到快捷键

> 已经装过旧版本的话，Chrome 不会自动把快捷键改成新的默认值：到 `chrome://extensions/shortcuts` 手动设成 Ctrl+Shift+Space，或移除扩展后重新加载。页面内的 Ctrl+Shift+Space 监听不受影响。

## 3. 配置 LLM 校验

在设置页"LLM 校验"里选后端，保存后点"测试校验"。这会用一句故意译错的样例跑一次真实请求，期望第 1 行的"银行"被改成"河岸"。

### 3a. 本地 Ollama（默认）

```powershell
winget install Ollama.Ollama
```

```powershell
ollama pull qwen2.5:3b
```

默认 Base URL 为 `http://localhost:11434/v1`，模型 `qwen2.5:3b`，Key 留空。

> 关于 `OLLAMA_ORIGINS`：请求由 Python 服务发出、不带浏览器 Origin，**通常不需要设置**。
> 如果 Ollama 仍返回 403（比如前面套了反代、或你改成让浏览器直连），按系统设置后重启 Ollama：
> - Windows：系统环境变量 `OLLAMA_ORIGINS=chrome-extension://*`
> - macOS：`launchctl setenv OLLAMA_ORIGINS "chrome-extension://*"`
> - Linux：systemd unit 里加 `Environment="OLLAMA_ORIGINS=chrome-extension://*"`

模型建议：3B 级别模型可能把正确译文改坏。如果统计里"修正率"长期超过约 30%，多半是模型在乱改，建议换 7B 以上（如 `qwen2.5:7b`）或云端模型。

### 3b. OpenAI 或其他兼容服务

Base URL 填服务地址（如 `https://api.openai.com/v1`），模型名，API Key。Key 只存在本机的 `settings.json`，设置页不会回显。

### 3c. ChatGPT 订阅登录（可选，非官方）

选"ChatGPT 订阅登录" → "用 ChatGPT 登录"，浏览器会打开 OpenAI 登录页，登录后回到设置页显示"已登录"。点"获取可用模型"可列出当前账号可用的模型。

⚠ 请先了解风险：
- 这是**非官方用法**：借用 Codex CLI 的公开 OAuth client 和 `chatgpt.com/backend-api/codex` 接口（社区逆向所得），OpenAI 未对第三方开放，接口随时可能变化或失效。
- 是否符合 OpenAI 使用条款并不明确，账号层面的风险需自行评估。
- 登录回调固定在 `http://localhost:1455`，与 Codex CLI 相同；Codex CLI 正在登录时会端口冲突。
- 令牌保存在数据目录的 `chatgpt_auth.json`，"退出"会删除它。
- 消耗的是订阅额度而不是 API 费用；推理强度建议 `low`。

## 4. 省 token 的设计

- 只有进入视口（含预加载一屏）的内容才翻译
- 以下句子只机翻、不进 LLM：少于 8 个字符或少于 4 个英文词；位于 `nav/header/footer/button/label` 内；已校验过（缓存命中）
- 请求是按行纯文本（不是 JSON）：`编号 原文⇥机翻`；system 提示固定不变，利于前缀缓存
- LLM 只输出有错的行 `编号|修正译文`，全对输出 `0`；`max_tokens` ≈ 本批机翻长度 × 1.2
- 术语表只附带本批原文中实际出现的条目
- 缓存：翻译过的句子都存在本地 SQLite（默认上限 20 万句，满了先删最久没用的，可在设置里调）。命中且已校验 → 机翻和 LLM 都不调；同一句在多个标签页同时出现只请求一次
- 换了校验模型后，已校对过的句子默认**不**重新校对；需要时在设置里打开"换模型重校"

设置页"本次会话统计"可以验证：输出 token 应远小于输入 token；刷新同一页面后机翻句数和 LLM 请求数不再增长。"每日用量"表按天累计，服务重启也不清零。

## 5. 安全

本地服务只监听 `127.0.0.1`，并且：
- 只接受 `Host` 为 localhost 的请求（防 DNS 重绑定）
- 必须带 `X-LiveTrans` 请求头（网页跨域无法伪造，防 CSRF）
- `Origin` 只接受 `chrome-extension://`，并在首次连接时绑定扩展 ID；其他扩展会被拒绝
- 设置、登录等接口只允许扩展自己的页面调用，content script 只能调翻译接口

重装扩展（或换了扩展文件夹路径）后扩展 ID 会变，设置页会提示 ID 不一致。此时用 `.\start.bat --reset-pairing`（Mac：`./start.sh --reset-pairing`）启动一次即可。

## 6. 开发与测试

```powershell
cd server
.\.venv\Scripts\python -m pytest -q
```

Mac：`cd server && .venv/bin/python -m pytest -q`（桌面翻译的测试只在 Windows 上跑，Mac 上会自动跳过）。

测试覆盖：校验输出解析（`0`、正常行、啰嗦输出、越界编号、空修正、原样抄回、长度异常、标签被改乱）、组批、术语保护、行内标签校验与来源回退、缓存命中 / LRU / 按天用量、换模型重校开关、并发去重、机翻 / LLM 失败降级、访问控制、429 冷却、ChatGPT 令牌刷新与 SSE 解析、OAuth 回调、设置迁移、单实例检测、桌面翻译的分段 / 中文区域过滤 / 粗体判断 / 何时占用快捷键。

## 7. 已知限制

- **机翻来源都是 Google 的非官方端点**，会按 IP 限流（HTTP 429）。目前按顺序使用两个限流互相独立的来源：
  `clients5.google.com/translate_a/t`（一个请求批量翻几十句，请求数最少）→ `translate.googleapis.com/translate_a/single`。
  某个来源被限流就冷却 10 分钟（连续限流翻倍，最长 1 小时）并自动切到下一个；全部不可用时弹窗会显示原因，页面保持原文。
  设置页统计里能看到各来源的冷却剩余时间。机翻层走 `MTProvider` 接口，可再加其他来源。
- 行内标签的分回依赖机翻保留 `<a i=N>` 占位；中文等语序差异大时，链接文字的边界可能和原文略有出入。
- 不处理 PDF、iframe 里的页面、图片文字；`<code>` 等代码片段原样保留。
- 服务没启动时插件不发请求；只在你主动按快捷键或选词翻译时提示怎么启动。
