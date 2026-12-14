# P2 · L1 对话核心、防抖、防串台与 Copilot 闭环

更新日期：2026-12-11。基于 FastAPI、PostgreSQL 17、LangGraph 实现 P2 全套核心后端能力，为 P3 闲鱼 Chrome/Edge 插件提供就绪接口与风控保障。

## 实现范围

1. **SKU 规格矩阵与交易规则接入混合检索**
   - [database/catalog.py](file:///d:/codexproject/BussinessAgent/database/catalog.py)：将商品已发布的 `skus`（外径/内径/折叠尺寸、容量、承重、材质、耐温、机洗/微波/洗碗机、安装条件、适用场景、标价）与 `trade_rules`（成色、包邮/偏远地区补差价或不发货、默认快递、截单时间、一口价与多件优惠）结构化转为 `KnowledgeEntry`，证据 ID 遵循 `catalog:<uuid>:(faq<n>|sku:<sku_id>|rule:<condition|shipping|bargain>):v<version>` 并纳入 `evidence_is_current` 版本栅栏校验。
   - **底线严格隔离**：`trade_rules.bargain.minimum_prices` 永不进入买家问答证据；仅在服务端 L1 分流内部比对。
   - [agent/retrieval.py](file:///d:/codexproject/BussinessAgent/agent/retrieval.py)：升级为“精确关键词/别名命中 + 日百同义词组召回 + 字符 2-gram 模糊相似度”分层混合检索，保持范围过滤与最新版本优先语义不变。

2. **入站防抖聚合（会话级连发合并）**
   - [database/repository.py](file:///d:/codexproject/BussinessAgent/database/repository.py) 在 `agent_turns` 增加 `ready_at`、`merged_text`、`merged_message_ids`、`image_urls`。
   - 可通过环境变量 `BUSSINESS_AGENT_DEBOUNCE_SECONDS` 或 `ConversationService(..., debounce_seconds=...)` 开启（如 `1.5~2.5s`，默认 `0.0` 保持离线回归高速运行）。同一会话在窗口内连发多条碎句时合并到当前 `pending` turn 并顺延执行窗口，合并为单轮推理。

3. **多轮对话历史、槽位与商品卡防串台**
   - [schemas/messages.py](file:///d:/codexproject/BussinessAgent/schemas/messages.py) 与 [routes/conversations.py](file:///d:/codexproject/BussinessAgent/routes/conversations.py)：`POST /api/v1/conversations/{id}/messages` 新增可选 `item_card`（支持 `product_id`/`source_url`/`title`/`compare`）与 `image_urls`（最多 4 张）。
   - `catalog.bind_item_card` 支持信道商品卡锚定主商品（切换覆盖）与多商品对比（最多保留 3 件）。
   - [agent/graph.py](file:///d:/codexproject/BussinessAgent/agent/graph.py) 与 [agent/prompts/pre_sale.md](file:///d:/codexproject/BussinessAgent/agent/prompts/pre_sale.md)：向模型传入最近 10 轮 `recent_history`、自动提取的 `buyer_slots`（尺寸 cm、偏远地区、报价、件数）及 `buyer_image_summary`，支撑“32cm 炒锅放得下吗”等尺寸适配推荐与多轮防串台。

4. **买家图片理解、L1 智能分流与敏感词硬拦截**
   - [agent/buyer_vision.py](file:///d:/codexproject/BussinessAgent/agent/buyer_vision.py)：复用多模态视觉模型提取买家破损/少件/量尺图片摘要；未配置视觉模型或超时时安全降级，不阻塞主流程。
   - [agent/l1_triage.py](file:///d:/codexproject/BussinessAgent/agent/l1_triage.py)：
     - 情绪升级（投诉/差评/小法庭/平台介入）→ `emotion_escalation`（`priority="urgent"`，转人工 + 安抚草稿）。
     - 售后破损/少件/质量反馈 → `after_sale_damage`（`priority="high"`，附带图片摘要 + 转 `waiting_human`）。
     - 改地址/取消订单/明确转人工 → `order_or_address` / `human_requested`。
     - 砍价分流：一口价商品自动引用 `rule:bargain`；询问底价或低于 `minimum_price_fen` 转人工且绝不泄露底线。
     - `check_outbound_safety`：在图校验与出站前双重硬拦截微信号/QQ/手机号/站外链接/私下转账及未经证实的赔付或仅退款承诺，命中立即转人工（`safety_blocked=True`）。

5. **Copilot 运行模式与一键沉淀 FAQ 闭环接口**
   - [database/copilot.py](file:///d:/codexproject/BussinessAgent/database/copilot.py) 与 [routes/copilot.py](file:///d:/codexproject/BussinessAgent/routes/copilot.py)：
     - `PATCH /api/v1/shops/{shop_id}/copilot-mode`：切换店铺运行模式（`auto` / `copilot` / `shadow`）。`copilot` 与 `shadow` 模式仅记录建议，绝不入队自动发送。
     - `GET /api/v1/desk/conversations/{conversation_id}/copilot`：读取当前绑定商品、最新与历史 Copilot 建议及交接卡片。
     - `POST /api/v1/desk/copilot/{suggestion_id}/adopt`：记录坐席采纳/微调/忽略，支持 `send=true` 直接通过人工消息通道发送。
     - `POST /api/v1/desk/products/{product_id}/faqs/from-reply`：人工回复一键沉淀为商品 FAQ 并发布新版本（含跨店隔离 `404`、版本乐观锁 `409`、上限校验 `422`）。

## 自动化验证

新增 [tests/test_p2_l1_copilot.py](file:///d:/codexproject/BussinessAgent/tests/test_p2_l1_copilot.py)，覆盖敏感词拦截、同义词/模糊混合检索、入站防抖合并碎句、商品卡切换防串台、历史窗口、买家破损图视觉摘要、情绪升级、议价底线隔离、Copilot 模式不出站、采纳发送以及一键沉淀 FAQ 全链路。

```powershell
python -m pytest -q --tb=line
```

- 全量回归结果：**189 passed in 29.95s**（退出码 0，无跳过）。
- 真实模型连通检查（`python -X utf8 -m scripts.verify_p0_model`）：仍因当前网络/代理 TLS 连接失败报 `APIConnectionError`，系统按契约安全转入 `waiting_human`；在线真实文本/视觉模型效果待网络恢复及配置视觉模型后补充验收。
