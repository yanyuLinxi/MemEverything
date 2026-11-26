# MemEverything 系统架构与功能设计文档

## 1. 项目定位

**MemEverything** 是一个独立的本地个人数字记忆底座（Data & Capability Layer），借鉴 **Obelisk** 的「多 Provider → 统一共享层 → 正交查询原语 + 长期记忆层」设计思想：

* **上游解耦**：把 **Screenpipe** 作为屏幕与无障碍采集驱动（不二开 Rust 源码），并只读挂载本地确定性数据源（微信 `msg/file/YYYY-MM/` 明文文件目录、Chrome 本地 `History` / `Downloads` 临时只读快照）。
* **下游开放**：不内置定时调度与上层总结业务，通过标准 **MCP Server（13 个原语）** + **CLI（`memeverything` / `mem`）** 向任意外部 Agent 与后期可视化面板提供干净、结构化、可组合的数据支撑。
* **仓库与数据目录**：
  * GitHub 私有仓库：`yanyuLinxi/MemEverything`
  * 本地代码：`/Users/linxi/linxiWorkspace/MemEverything`
  * 本地数据：`~/.memeverything/`（`memeverything.sqlite`、`memories/*.md`、可选 `categories.json`）

---

## 2. 总体架构

```mermaid
flowchart TD
    subgraph UP["上游只读数据源"]
        SP["Screenpipe 本地服务 (localhost:3030)"]
        WXF["微信明文文件目录 (msg/file/YYYY-MM)"]
        CHR["Chrome 只读快照 (History / Downloads)"]
    end

    subgraph CORE["MemEverything 本地记忆底座"]
        subgraph ADP["全平台 Provider Adapters"]
            P1["WeChat Provider (聊天 / 侧边栏 / 文件关联)"]
            P2["Feishu Provider (无障碍聊天 / 云文档阅读)"]
            P3["Chrome Provider (前景停留 / 域名与分类占比 / 下载溯源)"]
            P4["WeChatAppEx Provider (公众号文章 / 小程序)"]
        end

        DB[("统一共享层 memeverything.sqlite\nsessions · messages · readings · activities · artifacts · local_files · memories")]
        MEM["Memory Layer (~/.memeverything/memories/*.md)"]

        subgraph API["统一能力面"]
            MCP["MCP Server (memeverything-mcp, 13 tools)"]
            CLI["CLI (memeverything / mem)"]
        end
    end

    subgraph DOWN["外部上层消费者（完全解耦）"]
        A1["问答与检索 Agent"]
        A2["定期总结与防遗漏 Agent"]
        UI["后期可视化与 Recap 面板"]
    end

    SP --> P1 & P2 & P3 & P4
    WXF --> P1
    CHR --> P3
    P1 & P2 & P3 & P4 --> DB
    MEM <--> DB
    DB --> MCP & CLI
    MCP & CLI --> A1 & A2 & UI
```

---

## 3. 统一共享层数据模型（`~/.memeverything/memeverything.sqlite`，WAL 模式）

| 表名 | 核心字段 | 作用与能力支撑 |
| :--- | :--- | :--- |
| `sessions` | `id`, `source`, `chat_name`, `chat_type`, `aliases_json`, `last_opened_at`, `last_message_at`, `last_sender_role`, `last_sidebar_preview`, `last_sidebar_time`, `has_unopened_update` | 统一微信与飞书会话，自动归一化合并 OCR 标题抖动（如空格/圆圈编号前缀），携带未回复与未点开防遗漏状态 |
| `messages` | `id`, `source`, `session_id`, `sender_role` (`me`/`other`/`system`), `sender_name`, `content`, `normalized_content`, `msg_type`, `observed_at`, `chat_time_hint`, `source_frame_id`, `seen_count`, `dedup_hash` | 干净去重后的双向对话记录，支持滑动窗相似度去重与 1 字 OCR 错字合并 |
| `local_files` | `id`, `source` (`wechat_file`/`chrome_download`), `abs_path`, `filename`, `normalized_name`, `ext`, `size_bytes`, `mtime`, `source_url`, `indexed_at` | 微信 `msg/file/`（限定深度 1 避开解压目录噪声）与 Chrome `Downloads`（带下载来源 URL）明文索引 |
| `artifacts` | `id`, `source`, `session_id`, `message_id`, `display_name`, `size_hint`, `local_path`, `source_url`, `ext`, `size_bytes`, `file_mtime`, `status`, `match_confidence` | 聊天文件卡片与本地绝对路径关联表（区分 `matched` 与 `not_downloaded_locally`） |
| `readings` | `id`, `source` (`feishu_doc`/`chrome`/`wechat_article`/`wechat_miniprogram`), `title`, `author_or_domain`, `url`, `content_excerpt`, `dwell_seconds`, `first_seen_at`, `last_seen_at`, `dedup_key` | 统一存储飞书云文档、Chrome 网页、微信公众号文章与小程序页面内容及累计阅读时长 |
| `activities` | `id`, `source`, `app_name`, `subject`, `category`, `url`, `start_at`, `end_at`, `duration_seconds`, `frame_count` | 前台有效停留时间片，原生支撑按平台/域名/分类/小时的时长与百分比占比分析 |
| `memories` | `id`, `title`, `file_path`, `summary`, `tags_json`, `evidence_refs_json`, `created_at`, `updated_at` | Obelisk 风格长期记忆注册表（Markdown 文件 + YAML Frontmatter + 原始证据链接） |
| `sync_state` | `key`, `value`, `updated_at` | 维护 Screenpipe `frame_id`、Chrome `visit_time`/`download_time` 增量水位线 |

---

## 4. 核心功能点详解（全三期已落地）

### 4.1 微信聊天与文件（WeChat Provider）
* **动态窗口锚点（缩放/拖动/多屏自适应）**：每帧依据 `搜索`、同水平线标题文本、`发送`/`⋯` 动态计算 `(chat_left, chat_right, chat_top, chat_bottom)`，其中 `chat_top` 按窗口高度比例计算，小窗口缩放同样准确。
* **并排重叠窗口双层严格隔离**：
  * **上游采集层**：Screenpipe 开启 `--focused-window-screenshots=true`，在 OCR 前直接将非焦点相邻窗口涂黑屏蔽；
  * **下游解析层**：微信聊天区右边界严格锁定在 `发送` 按钮右侧 `send_el.right + 0.012`（零额外溢出余量），且同行水平间隙超过 `0.075` 时拆分为独立文本段，兼顾所有历史帧与极端贴边窗口（如紧贴微信右缘的 PDF 页码 `1/8`）。
* **右键菜单过滤**：检测到聊天区同时出现 `复制`/`转发`/`收藏`/`删除` 等上下文菜单项（≥ 4 项）时自动跳过正文提取，避免弹窗污染消息库。
* **双保险发言人归属**：归一化相对坐标主判 `[我]`/`[对方]`；对折行占满整宽的超长消息，按需对本地帧边缘采样 1~3 个像素 RGB 值（微信绿气泡 = `me`，白/深灰 = `other`）。
* **多帧去重与会话归一化**：结合 `SequenceMatcher` 与字符 2-gram Jaccard（≥ 0.85）跨帧去重，自动折叠 1 字 OCR 抖动（如「容哥」并入「睿哥」）；会话名剥离前导图标噪声（如 `④`）与空格差异自动归并。
* **侧边栏未点开预警**：提取左侧会话列表时间与摘要，识别有新动态但尚未在 Mac 主窗口打开的会话（`has_unopened_update = true`）。
* **本地明文文件关联**：只读扫描 `msg/file/YYYY-MM/`（深度上限 1，自动跳过解压包内的 `node_modules`/代码树），支持截断文件名（如 `01-网谷1037商业...v5.md`）+ 文件体积误差校验 + 时间临近度多维打分匹配，输出本地绝对路径。

### 4.2 飞书聊天与云文档（Feishu Provider）
* **无障碍树直读**：优先读取 Screenpipe 捕获的飞书 `accessibility` 树（零 OCR 错字），过滤 `height < 0.004` 的不可见滚出节点。
* **自动区分消息视图与文档视图**：
  * 消息视图：动态划分左侧导航栏、中间会话列表（产出未点开预警）与右侧聊天正文（区分 `[我]`/`[对方]` 与机器人卡片）；
  * 云文档/知识库视图：提取文档标题与可见正文摘录，写入 `readings(source='feishu_doc')` 与 `activities(category='docs')`。

### 4.3 浏览器浏览占比与下载溯源（Chrome Provider + History/Downloads 只读快照）
* **无锁只读快照**：每次同步将 Chrome `History`（含 `-wal`/`-shm`）复制到临时目录以 `mode=ro` 打开，完全不锁运行中的 Chrome；自动清理飞书等网页标题中嵌入的不可见零宽字符与未读数前缀 `(78 封私信)`，自动过滤 `chrome://`、`devtools://` 等内部页面。
* **双源融合与顶部标签栏过滤**：Screenpipe 前台 Chrome 帧过滤顶部标签栏/工具栏（`y <= 0.105` 与 `AXRadioButton`），提取网页可见正文，并通过标题与 Chrome History 快照关联补齐精确完整 URL 与域名。
* **域名/分类/页面/小时多维占比分析**：内置覆盖 9 大类的域名分类器（`work_docs`、`dev_tech`、`ai_research`、`social_community`、`video_media`、`news_reading`、`search_tools`、`shopping_life`、`other`），支持通过 `~/.memeverything/categories.json` 自定义覆盖；`get_browser_stats` 直接输出各域名/分类停留秒数、百分比占比与 Top 页面清单。
* **下载文件溯源**：同步 Chrome `downloads` 表，将本地下载路径（如 `~/Downloads/xxx.pdf`）与来源网页 URL（`tab_url`/`referrer`）绑定，可通过 `find_files(source="chrome")` 一键回溯“这个文件是从哪个网页下的”。

### 4.4 微信公众号与小程序（WeChatAppEx Provider）
* 支持独立 `WeChatAppEx` 进程窗口及内嵌在 `微信` 进程下的非主聊天窗口回退识别。
* **公众号文章**：识别 `原创`/`发表于`/`阅读`/`在看`/`赞`/日期行等特征，提取文章标题、公众号来源名、正文摘录与阅读时长，写入 `readings(source='wechat_article')` 与 `activities(category='news_reading')`。
* **微信小程序**：提取小程序标题、页面核心可见文字与停留时长，写入 `readings(source='wechat_miniprogram')` 与 `activities(category='miniprogram')`，方便回查票务、行程、订单、比价等信息。

### 4.5 严格「精确优先 → 深入模糊」匹配与实体消歧（纯 SQLite，对齐 Obelisk）
* **三级严格递增匹配管道（绝不污染精确结果）**：
  1. **Tier 1 精确匹配（`exact`）**：精确名称、别名或子串匹配，命中即短路返回；
  2. **Tier 2 标准拼音同音（`pinyin`）**：仅当 Tier 1 返回 0 条时触发（如「**龚**宇航」命中「**公**宇航京东风控」）；
  3. **Tier 3 模糊音与相似度（`fuzzy_pinyin`）**：仅当 Tier 1/2 均无命中时触发，对声母平翘舌（`zh↔z`、`ch↔c`、`sh↔s`）、前后鼻音（`ang↔an`、`eng↔en`、`ing↔in`）及次级 `n↔l` 进行逐音节折叠（如「**周**雅**怡**」命中「**邹**雅**毅**」），并返回 `match_mode` 与 `match_score`。
* **同名联系人消歧（Disambiguation）与永久别名**：
  * `get_chat_history` 支持显式 `session_id` 精确锁定唯一会话；
  * 当 `person` 同时命中 **≥ 2 个不同会话**（如微信「张伟」与飞书「张伟」）且未传 `session_id` 或 `allow_multiple=True` 时，返回 `status: "ambiguous"` 与 `candidates` 列表（含 `session_id`、平台、最近 2 条聊天预览），绝不将两个人的消息混排；
  * 提供 `set_session_alias`（CLI：`mem alias`）为常用或同名会话绑定永久别名，后续直接走 Tier 1 精确唯一命中。
* **多维联系人浏览（解决记不住名字）**：
  * `list_chats` 支持 `sort_by`: `recent`（最近活跃）、`frequency`（消息频次）、`dwell`（前台停留时长）、`pinyin`（拼音 A→Z），每条附带 `last_message_snippet`、`aliases` 与 `dwell_seconds`。
* **纯 SQLite 模糊主题召回（对齐 Obelisk，不引入本地向量库）**：
  * 经核验 `tommy0103/obelisk` 同样坚持纯 SQLite（零向量库/Embedding 依赖），采用「Scope First + 多词扩展 + 摘要目录扫描」让上层 Agent 完成语义理解；
  * `search_memory` 与 `list_readings` 支持多关键词 OR 列表 `queries`（按命中词数 + 时长 + 时间排序），`list_readings(compact=True)` 输出轻量阅读目录（标题/域名/URL/180 字摘要），用于快速召回「前几天看过关于精力提高的内容」这类意近词不同场景。

### 4.6 Obelisk 风格长期记忆层（Memory Layer）
* 严格区分「原始证据层」与「沉淀记忆层」：外部 Agent 提炼出的高价值结论（如人物背景、项目共识、长期决策）可通过 `save_memory` 写入 `~/.memeverything/memories/<slug>.md`（带 YAML Frontmatter）并注册到 `memories` 表，保留 `evidence_refs` 溯源至原始会话/帧/网页，支持标签筛选与同音模糊召回。

---

## 5. 统一对外能力面（14 个 MCP 工具 + CLI）

| MCP 工具 | 对应 CLI | 功能说明 |
| :--- | :--- | :--- |
| `sync_now` | `mem sync` | 手动触发 Screenpipe + 微信文件 + Chrome History/Downloads 增量同步 |
| `overview` | `mem overview` | 跨平台活跃总览（消息、会话、未回复/未点开数、阅读数、长期记忆数、文件数、各源时长占比） |
| `list_chats` | `mem chats` | 支持 `sort_by`（`recent`/`frequency`/`dwell`/`pinyin`）、人名精确优先模糊匹配、未回复/未点开筛选，附最近消息预览 |
| `get_chat_history` | `mem history` | 支持 `person`（三级匹配 + 同名消歧返回 `ambiguous` 候选）或精确 `session_id` 拉取去重双向对话与本地文件路径 |
| `set_session_alias` | `mem alias` | 为指定 `session_id` 绑定永久别名/备注，彻底解决同名与外号定位 |
| `search_memory` | `mem search` | 跨消息、阅读、文件、长期记忆的精确优先搜索，支持多词 OR（`queries`）与拼音/模糊音回退 |
| `find_files` | `mem files` | 检索微信本地文件与 Chrome 下载文件的绝对路径、发送人或来源 URL |
| `get_period_bundle` | `mem bundle` | 面向外部总结 Agent 的批量数据包（分组对话 + 文件 + 未回复 + 未点开预警 + 阅读 + 增量游标 `next_message_id`） |
| `get_time_stats` | `mem stats` | 跨平台前台停留时长与占比统计（`app`/`source`/`subject`/`category`/`hour`） |
| `get_browser_stats` | `mem browser-stats` | Chrome 专项浏览时长与占比分析（`domain`/`category`/`page`/`hour` + Top 页面） |
| `list_readings` | `mem readings` | 检索飞书云文档、Chrome 网页、微信公众号文章与小程序；支持 `queries` 多词 OR 排序与 `compact=True` 轻量目录 |
| `save_memory` | `mem memory save` | 写入 Markdown 长期记忆并关联原始证据引用 |
| `list_memories` | `mem memory list` | 按标签或关键词（含同音模糊）检索长期记忆 |
| `delete_memory` | `mem memory delete` | 按 ID 删除指定长期记忆及对应 Markdown 文件 |

---

## 6. 测试矩阵（保留并持续扩充）

| 测试文件 | 覆盖场景 |
| :--- | :--- |
| `tests/test_wechat_parser.py` | 动态窗口缩放/拖动不变性、右键菜单过滤、满行消息 1px 绿气泡色兜底、截断文件名模糊匹配 |
| `tests/test_feishu_parser.py` | 飞书三栏无障碍聊天解析、侧边栏预警、飞书云文档阅读视图 |
| `tests/test_storage_and_mcp.py` | OCR 1 字抖动去重、中文子串检索、文件关联、`get_period_bundle` 增量游标、时长统计 |
| `tests/test_chrome_and_appex.py` | Chrome 只读快照同步、零宽字符/未读前缀清理、域名与分类占比计算、下载 URL 溯源、Chrome 顶部标签栏过滤、WeChatAppEx 公众号文章与小程序识别、Memory Layer 读写/同音召回/删除 |
| `tests/test_retrieval_disambiguation.py` | 严格精确优先短路、模糊音平翘舌匹配（`周雅怡→邹雅毅`）、同名联系人消歧（微信/飞书双「张伟」返回 `ambiguous` + `session_id`/别名精确拉取）、多维联系人排序（`frequency`/`dwell`/`pinyin`）、纯 SQLite 多词 OR 主题召回（「精力提高」）+ `compact` 阅读目录 + MCP stdio 实测 |
| `tests/test_e2e.py` | 全链路端到端对抗测试：同音字查人（`龚宇航→公宇航`、`张涵→张晗`）、同音字搜正文（`锐哥→睿哥`）、微信并排「冷兔」窗口零泄漏隔离、满行回复消除未回复状态、文件截断匹配与未下载标注、跨四平台同步与真实 `memeverything-mcp` stdio 子进程 JSON-RPC 往返验证 |
