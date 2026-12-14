# BussinessAgent 开发手册（v1 · 闲鱼日用百货 L1 导购与 Copilot）

更新时间为 2026-12-09。项目目录为 `D:\codexproject\BussinessAgent`。

**v1 主线定位：闲鱼 Chrome/Edge 插件 + 日用百货 L1（专业售前导购 + 智能分流 + Copilot 草稿）+ `/desk` 商家工作台。**

默认以 **Copilot 模式** 运行：AI 实时读取当前会话与商品上下文，生成带引用证据的回复草稿与转人工摘要，由人工确认或微调后发送；针对纯参数/夜间时段可按规则开启 **Auto 自动发送**（带防封延迟与敏感词硬拦截）。

---

## 1. v1 范围与模块边界

| 类别 | 模块与定位 | v1 处理策略 |
| --- | --- | --- |
| **核心主线** | 闲鱼 Chrome/Edge 插件（待建 `extension/`） | 寄生于 `goofish.com/im` 与商品详情页；抓包为主、DOM 为辅，提供商品一键入库与 IM 侧边栏 Copilot / 可选 Auto 发送。 |
| **核心主线** | 日用百货 L1 决策与知识引擎（`agent/`、`memory/`、`database/catalog.py`） | 吃透商家商品文档、SKU 规格矩阵、主图/详情图与闲鱼交易规则；支持连发防抖、多轮防串台、尺码/容量推荐与精准转人工。 |
| **核心主线** | 商家工作台 `/desk`（`routes/desk.py`、`web/`） | 负责商品录入（链接/详情图 AI 识图/Excel-CSV 批量导入 SKU）、规则与议价底线配置、Copilot 待人工处理与知识一键沉淀。 |
| **底层底座** | FastAPI + PostgreSQL 17（`server/`、`database/`） | 沿用现有 PostgreSQL 事务队列与版本栅栏，补齐连接池（`psycopg_pool`）与混合检索；单机 SQLite 便携版留待 v1 闭环后再打包。 |
| **回归工具** | `/demo/chat`（`routes/pages.py`、`routes/conversations.py`） | 保留用于无浏览器环境下的离线联调与自动化回归测试。 |
| **冻结支线** | 微信客服（`wechat_kf`）、网页插件（`widget`）、闲管家上货（`goofish_listings`） | **v1 保持现状冻结，不删除也不再扩展功能**，避免分散主线精力。 |

---

## 2. 当前代码基线与待补缺口

以下基于 2026-12-08 工作区代码核验：

| 层次 | 已有基础 | v1 需要解决的缺口 |
| --- | --- | --- |
| **Web 与并发** | [server/main.py](file:///d:/codexproject/BussinessAgent/server/main.py)、[server/service.py](file:///d:/codexproject/BussinessAgent/server/service.py)、[database/repository.py](file:///d:/codexproject/BussinessAgent/database/repository.py) 已实现 `FOR UPDATE SKIP LOCKED` 队列、`reception_version` 乐观锁、`failed`/`unknown` 区分 | `_connect()` 每次新建连接，缺 `psycopg_pool` 连接池；`0.25s` 轮询每次先跑全表过期 `UPDATE`；`repository.py`（1400+ 行）职责过重待拆分。 |
| **模型与编排** | [agent/graph.py](file:///d:/codexproject/BussinessAgent/agent/graph.py)、[agent/model_client.py](file:///d:/codexproject/BussinessAgent/agent/model_client.py)、[schemas/agent_decision.py](file:///d:/codexproject/BussinessAgent/schemas/agent_decision.py) 已实现预算控制、JSON Mode 与证据校验 | **知识割裂**：`ConversationService` 给 LangGraph 传的是静态 `DEMO_KNOWLEDGE`，未接已发布的 `catalog_products`；缺少独立的多模态视觉模型配置 `BUSSINESS_AGENT_VISION_MODEL_*`。 |
| **商品知识库** | [database/catalog.py](file:///d:/codexproject/BussinessAgent/database/catalog.py)、[agent/catalog_faq.py](file:///d:/codexproject/BussinessAgent/agent/catalog_faq.py)、[agent/retrieval.py](file:///d:/codexproject/BussinessAgent/agent/retrieval.py) 已实现版本发布、原文回填与变更拦截 | 缺结构化 **SKU 规格矩阵**、**闲鱼交易规则**（偏远邮费/议价底线/成色/截单时间）、详情图视觉提取、Excel/CSV 导入；检索仅靠精确子串，泛化召回弱。 |
| **对话与记忆** | [memory/context.py](file:///d:/codexproject/BussinessAgent/memory/context.py)、[memory/customer_notes.py](file:///d:/codexproject/BussinessAgent/memory/customer_notes.py) 已实现基础正则提取与确认记忆 | 缺**入站连发防抖（2s 聚合）**、**近期对话历史窗口**、商品简称/卡片绑定防串台、情绪/违禁词识别及 Copilot 交接摘要。 |
| **前端与渠道** | [web/templates/desk.html](file:///d:/codexproject/BussinessAgent/web/templates/desk.html) 已实现工作台基础视图 | 缺 **闲鱼 Chrome/Edge 插件**、Copilot 一键采纳与“人工回复一键沉淀为 FAQ”闭环。 |

---

## 3. v1 目标架构与核心机制

```mermaid
flowchart TD
    X["闲鱼网页版 IM / 商品页"] -->|"Fetch/XHR/WS 监听 + DOM 兜底"| E["Chrome/Edge 插件 (MV3)"]
    E -->|"1.5~2.5s 防抖聚合 + 商品卡/图片上下文"| API["FastAPI 网关 (PostgreSQL 连接池)"]
    API --> P["预处理：买家图片识图 / 情绪与违禁词嗅探"]
    P -->|"情绪爆炸 / 查单 / 售后 / 缺资料"| H["L1 精准转人工 + Copilot 摘要与草稿"]
    P -->|"售前 / 规格 / 邮费 / 议价规则"| C["混合检索 (SKU矩阵 + PG全文/语义 + 近期历史)"]
    C --> G["LangGraph 决策 + 证据一致性复核"]
    G -->|"Copilot 模式 (默认)"| E
    G -->|"Auto 模式 (仅纯参数/指定时段)"| S["拟人延迟 + 站外引流硬过滤 + 人工打字打断"]
    S --> E
    H -->|"人工确认发送后一键沉淀 FAQ"| KB["/desk 商品知识库飞轮"]
```

### 3.1 Copilot 默认模式与可选 Auto 托管契约

| 运行模式 | 触发条件 | 系统行为 |
| --- | --- | --- |
| **Copilot（默认）** | 所有新会话默认开启 | 后台生成 `draft_text`、引用证据 ID、L1 分流标签与交接摘要，推送到插件侧边栏；人工点击“填入”或“发送”，绝不擅自发给买家。 |
| **Auto（可选托管）** | 商家显式开启（全天纯参数 / 夜间模式） | 仅当命中 `pre_sale_auto_safe` 或 `bargain_policy` 且证据完整时自动回复；遇到查单、售后、情绪升级、缺资料或未配置底线的砍价，自动降级为 `waiting_human` 并在侧边栏出草稿。 |
| **Shadow（静默评测）** | 新商品/新规则灰度期 | 仅跑决策与记录 `agent_turns`，不推送发送动作，用于 `/desk` 核对准确率。 |

### 3.2 插件抓取与闲鱼防封红线

1. **采集策略（抓包为主、DOM 为辅）**：在插件 `MAIN` world 注入轻量脚本监听闲鱼 IM 的 `fetch`/`XHR`/`WebSocket` 响应，解析稳定的会话 ID、买家 ID、商品卡元数据（`item_id`、标题、价格、主图）及文本/图片消息；DOM `MutationObserver` 仅作增量补充与输入框状态感知。
2. **人工优先防冲突**：若检测到客服正在输入框打字或刚手动发送过消息，立即挂起/取消当前待派发的 Auto 回复。
3. **拟人节奏与冷却**：Auto 发送前增加随机延迟（如 `2~5s`），同买家设置回复冷却窗口，避免 0.1 秒机械秒回。
4. **站外引流与承诺硬拦截**：出站发送前做确定性规则过滤，**严禁输出微信号、QQ、手机号、站外链接及未经资料证实的赔付/退货承诺**，命中直接拦截并转 Copilot 人工处理。

---

## 4. 日用百货 × 闲鱼 L1 业务设计

### 4.1 「1 分钟配好一个商品」数据模型

在 `catalog_products` 基础上，每件商品由 3 部分结构化资料构成：

1. **SKU 规格与属性矩阵**
   - 物理尺寸（外径/内径/折叠尺寸，单位 cm）、容量/承重、材质（PP/PET/304不锈钢等）、耐温与清洗说明（能否机洗/进微波炉/洗碗机）、安装条件（免打孔适用墙面）。
   - 多规格映射（如：小号/中号/大号、单个装/3个装、颜色差异与对应价格）。
2. **闲鱼专属交易规则**
   - 成色说明（全新未拆/工厂尾单/微瑕说明）。
   - 邮费与发货（是否包邮、偏远地区如新/藏/青/宁/甘/蒙补差价或不发、默认快递、当天截单时间）。
   - 议价底线（一口价不刀 / 多件优惠规则 / 最低可接受让利，未配置时遇到砍价一律转人工）。
3. **三条低门槛录入路径**
   - **闲鱼商品页一键抓取**：在插件内点击“导入当前商品”，抓取标题、价格、描述与主图/详情图 URL。
   - **详情图 AI 视觉提取**：入库时调用多模态视觉模型解析主图/详情图中的尺寸图、参数表、禁忌提示，自动生成结构化属性与问答草稿（保留来源图片锚点），商家核对后发布。
   - **Excel / CSV 批量导入**：支持日百商家直接上传标准 SKU 表格批量建库与更新。

### 4.2 多轮对话防串台与参数推荐

- **信道商品卡锚定**：每次消息入站记录当前窗口绑定的 `item_id`；买家在会话中发送新商品卡片时，更新 `primary_item_id`，并在对比场景下保留 `compared_item_ids`（最多 3 个）。
- **记忆窗口 + 槽位**：向模型传入最近 `6~10` 轮对话原文及当前显式槽位（当前商品、已选 SKU、买家报出的尺寸/地区约束如“厨房缝隙 18cm”“发新疆”）。
- **几何与适配推荐**：针对“32cm 炒锅放得下吗”“玄关宽 45cm 买哪个号”，模型读取精确内径/外径做对比推理（预留合理余量），回答时必须引用对应 SKU 规格证据。

### 4.3 L1 智能分流与知识自生长

- **精准转人工场景**（绝不编造，打包上下文生成交接卡 + Copilot 草稿）：
  - **查单/物流/改地址**：提取买家诉求与关联商品，草稿提示坐席核对订单。
  - **售后/破损/少件**：若买家发了图片，先用视觉模型概括图片内容（如“杯盖边缘有裂纹”），交接卡展示“诉求 + 图片摘要 + 推荐安抚草稿（不含擅自赔付金额）”。
  - **情绪升级**：识别愤怒/投诉/平台介入倾向，优先安抚并标红置顶。
  - **知识缺口**：资料未覆盖的新问题；当人工在插件/工作台手动回复后，提示 **「一键沉淀为该商品新 FAQ」**，形成知识飞轮。

---

## 5. 环境与多模态模型配置

在保留现有 PostgreSQL 与模型配置的基础上，`.env` 新增视觉模型配置（文本模型与识图模型解耦，兼容任意 OpenAI 协议接口）：

| 配置项 | 作用 | 说明 |
| --- | --- | --- |
| `BUSSINESS_AGENT_DATABASE_URL` | 主库连接串 | `postgresql://bussiness_agent:<password>@127.0.0.1:55432/bussiness_agent` |
| `BUSSINESS_AGENT_TEST_DATABASE_URL` | 测试库连接串 | `pytest` 集成测试用临时 schema |
| `BUSSINESS_AGENT_ENABLE_MODEL` | 开启模型决策 | `true` 时走 LangGraph；`false` 仅走规则兜底 |
| `BUSSINESS_AGENT_MODEL_API_KEY` / `BASE_URL` / `NAME` | 文本推理模型 | 用于意图路由、多轮问答、Copilot 草稿生成 |
| `BUSSINESS_AGENT_VISION_MODEL_API_KEY` / `BASE_URL` / `NAME` | **多模态视觉模型（v1 新增）** | 用于入库阶段解析商品详情图参数、运行时识别买家发的破损/量尺图片；未单独设置密钥/地址时可回退复用文本模型配置 |
| `BUSSINESS_AGENT_DEMO_STAFF_TOKEN` | 工作台与插件鉴权 | 本地及插件请求工作台/Copilot 接口的 Bearer Token |

---

## 6. v1 分阶段实施计划（P0 → P4）

每个阶段按顺序推进，完成对应验证后再进入下一阶段。

### P0 · 底座加固与模型链路修通

1. **连接池与模块拆分**：在 [database/repository.py](file:///d:/codexproject/BussinessAgent/database/repository.py) 引入 `psycopg_pool.ConnectionPool` 替换每次新建连接；将并发抢占队列与超时期扫描拆开，避免空转写放大；逐步拆分过大的仓储文件。
2. **打通 LangGraph 与已发布商品库**：修复 [server/service.py](file:///d:/codexproject/BussinessAgent/server/service.py) 中仅加载静态 `DEMO_KNOWLEDGE` 的割裂问题，让模型路径直接检索当前店铺已发布的 `catalog_products` 与政策。
3. **补齐多模态视觉配置与连通性**：在 [agent/model_client.py](file:///d:/codexproject/BussinessAgent/agent/model_client.py) 增加视觉模型客户端（支持图文输入与超时预算），修正中文 Token 估算（不再用 3 倍虚高的 UTF-8 字节数），并用真实模型跑通一条端到端试聊。

**过关条件**：`pytest` 全量现有测试通过；开启模型模式后能基于 `/desk` 新发布的商品回答咨询且无超时/连接泄漏。

### P1 · 日用百货知识引擎（1 分钟建库）

**P1.1 状态（2026-12-09）**：SKU 规格矩阵与交易规则的模型、版本存储、坐席接口兼容更新已实现；单位、字段、JSON 示例及测试见 [P1.1 开发记录](docs/P1.1-SKU与交易规则.md)。旧商品可增量升级，旧工作台省略新字段时保留原配置。当前新字段尚未加入自动导购推理，录入表单留至 P1.3；P0.5 真实模型验收仍待完成。

**P1.2 状态（2026-12-09）**：URL/上传识图草稿接口、SKU/FAQ 图片来源锚点及显式发布链路已实现，详见 [P1.2 开发记录](docs/P1.2-详情图视觉草稿.md)。识图只生成待人工核对的草稿，来源存在不等于识别正确；真实视觉模型尚未配置，在线识图验收待完成。工作台入口留至 P1.3。

**P1.3 状态（2026-12-09）**：已在工作台接入 SKU/交易规则表单、识图草稿核对填入、CSV/XLSX 导入预览和整批事务发布。表单金额用元、表格金额用整数分；缺省列保留原规则，SKU 整组替换，任一版本冲突整批回滚。用法及限制见 [P1.3 开发记录](docs/P1.3-工作台与批量导入.md)。以上 P1.1/P1.2 的待办工作台入口现已补齐，结构化属性进入自动导购推理及真实识图效果仍待后续验证。

1. **扩展商品与交易规则模型**：扩展 [schemas/catalog.py](file:///d:/codexproject/BussinessAgent/schemas/catalog.py) 与 [database/catalog.py](file:///d:/codexproject/BussinessAgent/database/catalog.py)，支持 SKU 规格矩阵（尺寸/容量/材质/耐温/适用场景/价格）与闲鱼规则（成色、偏远邮费、截单时间、议价底线）。
2. **详情图视觉解析草稿**：新增 `agent/vision_catalog.py`，支持传入商品主图/详情图 URL 或上传图片，输出结构化规格与带来源锚点的 FAQ 草稿，由商家预览发布。
3. **Excel / CSV 批量导入**：在 `/desk`（[routes/desk.py](file:///d:/codexproject/BussinessAgent/routes/desk.py) 与 `web/static/desk-catalog.js`）增加 SKU 表格导入、规则表单与视觉草稿确认界面。

**过关条件**：能在 `/desk` 通过图片解析或 CSV 导入完成一件多规格日百商品发布，跨店隔离与版本并发冲突（409）测试通过。

### P2 · L1 对话核心、防抖、防串台与 Copilot 分流

**P2 状态（2026-12-11）**：已完成全部工程实现与离线全链路验收（**189 passed**），详见 [P2 开发记录](docs/P2-L1对话核心与Copilot闭环.md)。已打通 SKU 规格与交易规则混合检索（底线严格隔离）、入站防抖合并（`BUSSINESS_AGENT_DEBOUNCE_SECONDS`）、多轮历史窗口与信道商品卡防串台、买家图片视觉理解、情绪/破损/议价底线 L1 分流、站外引流与违规承诺硬拦截，以及 Copilot 运行模式/采纳记录/人工回复一键沉淀 FAQ 接口。当前可直接进入 P3（闲鱼 Chrome/Edge 插件）；P0.5 真实文本模型与真实视觉模型在线调用仍待本机网络访问外部模型 API 恢复后验收。

1. **入站防抖聚合**：实现 `1.5~2.5s` 会话级消息缓冲合并，同一买家连续发送多条消息合并为一轮推理（并在新消息到达时延后未开始的执行窗口）。
2. **上下文记忆与混合检索**：给 `agent/graph.py` 传入最近 `6~10` 轮对话历史与商品槽位（支持信道商品卡切换、多商品比较）；将 `agent/retrieval.py` 升级为 **PG 全文/模糊匹配（`pg_trgm`）+ 别名/语义召回**。
3. **多模态买家图片理解与 L1 分流**：买家发图时自动提取图片事实进入上下文；识别查单、售后、情绪、缺资料及超底线砍价，生成结构化交接卡片、Copilot 推荐草稿与站外引流敏感词硬过滤。
4. **Copilot 闭环接口**：新增插件/工作台共用的 Copilot 建议读取、采用记录与 **“人工回复一键沉淀为商品 FAQ”** 接口。

**过关条件**：离线模拟连发碎句、A/B 商品切换、尺寸适配推理、破损图片售后转人工、站外引流词拦截、以及一键沉淀 FAQ 全链路测试通过。

### P3 · 闲鱼 Chrome / Edge 插件（MV3）

1. **插件骨架（`extension/`）**：Manifest V3 扩展，配置服务地址与鉴权 Token，支持一键开关 Copilot / Auto。
2. **商品页一键抓取**：在闲鱼商品页识别标题、价格、描述与图片列表，一键推送到 `/desk` 触发 P1 视觉草稿生成。
3. **IM 聊天页 Copilot 侧边栏**：注入 `MAIN` world 网络监听 + DOM 兜底，实时同步当前窗口商品卡、聊天消息与图片；右侧边栏展示 L1 状态标签、引用证据、Copilot 草稿（一键填入/发送）、交接摘要及人工回复沉淀按钮。
4. **可选 Auto 安全发送**：按时段/纯参数规则开启时，带 2~5s 随机延迟、人工打字打断与敏感词拦截。

**过关条件**：在本地浏览器打开真实闲鱼测试账号，完成“商品页 1 分钟抓图入库 → IM 买家提问 → 侧边栏毫秒级出草稿 → 一键发送 / 人工沉淀 FAQ”完整演示。

### P4 · 黄金评测集与灰度验收

1. **构建 50~100 条日百黄金评测集**（`tests/eval_xianyu_l1.py`）：覆盖连发碎句、偏远地区邮费、多规格尺寸对比、议价底线博弈、破损图售后、Prompt 注入套取违规承诺等对抗样本。
2. **真实测试号灰度**：先用 Copilot 模式在真实闲鱼测试号运行 3~7 天统计草稿采纳率与错答率；确认零严重幻觉与零风控告警后，再针对夜间纯参数咨询开启 Auto 灰度。

---

## 7. 本地启动与常用排错

### 启动服务

```powershell
Set-Location -LiteralPath 'D:\codexproject\BussinessAgent'
conda activate BussinessAgent
docker compose up -d postgres
docker compose ps postgres
```

确认 PostgreSQL 为 `healthy` 后启动 FastAPI：

```powershell
python -m uvicorn server.main:app --host 127.0.0.1 --port 8000 --reload
```

- 商家工作台：http://127.0.0.1:8000/desk
- 离线试聊页：http://127.0.0.1:8000/demo/chat
- 接口文档：http://127.0.0.1:8000/docs

### 运行测试

```powershell
python -m pytest -q --tb=line
```

### 排错检查顺序

| 现象 | 检查顺序 |
| --- | --- |
| 模型或识图超时 / 连不上 | 查 `.env` 中的 `BUSSINESS_AGENT_MODEL_*`、`BUSSINESS_AGENT_VISION_MODEL_*`、`NO_PROXY` 与超时预算；先用 `python -X utf8 -m agent.model_client "大号多大" --product-id demo-b` 单测模型。 |
| 插件侧边栏没出草稿 | 先查浏览器控制台网络请求是否到达 FastAPI、Token 是否匹配、当前 IM 窗口是否抓到 `item_id` 与消息正文，再查 `agent_turns` 状态与 `handoff_reason`。 |
| 问 B 商品却用了 A 资料 | 核对插件上报的当前窗口 `item_card` 是否更新、会话商品槽位 `primary_item_id` 是否覆盖，以及检索过滤的 `shop_id` 与 `product_id`。 |
| Auto 模式不回复或被拦截 | 检查店铺 `auto_reply` 开关、会话是否处于 `human`/`waiting_human`、是否命中敏感词硬过滤或正处于人工打字防冲突冷却期。 |

### 开发与提交习惯

- 每次开发前核对当前所处阶段（`P0 → P4`），变更后附带**改动文件、实际执行的 `pytest` 命令与观察结果**。
- 严禁提交 `.env`、真实店铺 Cookie/Token 与买家原始隐私信息；闲鱼插件交互逻辑必须保留拟人延迟与敏感词红线。
