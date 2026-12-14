# BusinessAgent · 电商客服 Agent

一个本地电商客服原型。顾客在网页发消息，系统查询演示商品规格、店铺政策或订单物流，生成答复或追问，并把回复投递回原会话。

**商品知识库已接入本地商家工作台。** 商家可以录入真实商品资料，用本地试聊验证自动答复。已授权平台的实际收发单独验收。 [开发手册](./agent.md)

## 现在能做什么

| 能力 | 当前行为 |
| --- | --- |
| 商品和售后 | 查询商品大号尺寸、店铺退货流程。会话内可以切换商品后继续追问。 |
| 订单物流 | 按店铺、顾客查订单。多单时提示尾号，选定后可以继续追问最新物流。 |
| Agent 决策 | LangGraph 编排售前、售中、售后。按范围检索商品知识，从 PostgreSQL 读取店铺当前政策、订单与物流。入队前重查业务事实。 |
| 可靠收发 | 顾客消息按 `client_message_id` 去重。发送任务独立持久化，保留派发状态和渠道回执。 |
| 商品记忆 | 本地操作员可以关联顾客原始消息，记录已确认的上次商品。同店同顾客下次明确询问时才引用，默认有效 30 天。 |
| 坐席接管 | 本地演示坐席可通过接口接管本店会话。接管后继续保存顾客消息，取消待派发的自动回复，拦截接管前生成的旧结果。 |
| 人工回复与交回 | 接管坐席可提交人工消息，顾客页会标记为「人工坐席」。交回后只对新的顾客消息恢复自动接待。 |
| 商家工作台 | 固定导航分为运营总览、商品知识库、会话与日志、店铺设置。可以查看本店商品与待人工会话，接管或交回自动接待，设置退货政策。 |
| 商品知识库 | 商家粘贴链接、录入商品资料或从已授权的微信小店读取资料。AI 根据商品资料填写问答草稿，商家核对后发布。回复记录保留资料版本。 |
| SKU 与批量录入 | 工作台可编辑 SKU、邮费与议价规则，下载 CSV 模板、导入 CSV/XLSX，预览后整批发布；识图草稿需配置视觉模型并人工核对。见 [P1.3 使用说明](docs/P1.3-工作台与批量导入.md)。 |
| 网站聊天插件 | 将现有聊天页嵌入允许的网站。访客可咨询商品和店铺政策，经商家签发身份凭证的顾客可查本人订单。 |

已添加微信客服文本适配器，默认关闭，等待授权账号验证。插件托管和坐席 Skill/MCP 仍在计划中。演示页面默认使用预置店铺、顾客和订单数据。

## 本地启动

需要 Python 3.13 或更新版本和可用的 Docker Compose。以下命令使用 PowerShell 和 Conda，请在项目根目录执行。如果已有 `BussinessAgent` 环境，跳过创建环境的一行。

```powershell
conda create -n BussinessAgent python=3.13 pip
conda activate BussinessAgent
python -m pip install -e ".[dev]"
if (-not (Test-Path -LiteralPath '.env')) {
    Copy-Item -LiteralPath '.env.example' -Destination '.env'
}
```

编辑 `.env`，让 `BUSSINESS_AGENT_DB_PASSWORD` 和数据库连接串使用一致的密码。Compose 默认使用 PostgreSQL 17、数据库 `bussiness_agent` 和本机端口 `55432`。

```powershell
docker compose up -d postgres
docker compose ps postgres
```

看到 PostgreSQL 显示 `healthy` 后，先用规则模式启动网页演示。规则模式无需模型密钥。

```powershell
$env:BUSSINESS_AGENT_ENABLE_MODEL = 'false'
python -m uvicorn server.main:app --host 127.0.0.1 --port 8000 --reload
```

打开 [本地聊天页](http://127.0.0.1:8000/demo/chat)。[健康检查](http://127.0.0.1:8000/healthz)和 [API 文档](http://127.0.0.1:8000/docs)使用同一个端口。

| 想看什么 | 怎么试 | 预期结果 |
| --- | --- | --- |
| 规则答复 | 在聊天页发送「大号多大」或「怎么退货」 | 返回商品尺寸或店铺退货流程。 |
| 会话内商品切换 | 发送「切换到商品 B」，再问「那大号呢？」 | 返回「大号 80 × 50 厘米」。 |
| 多订单追问 | 打开 [多订单演示页](http://127.0.0.1:8000/demo/chat?order_scenario=multiple)，发送「我的订单到哪了」，然后选尾号 `1234` | 先提示候选，再返回该订单的物流。 |
| 跨会话商品记忆 | 按手册录入确认消息，从同店同顾客的新会话问「上次那个商品的大号尺寸是多少？」 | 有效记忆用于定位商品。若本会话已明确选定商品，则优先查询该商品。 |
| 坐席接管 | 打开 [商家工作台](http://127.0.0.1:8000/desk)，选择本店会话并点击接管 | 会话显示「人工」，后续顾客消息出现在工作台。 |
| 人工回复与恢复 | 在工作台发送一句人工回复，再点击恢复自动 | 顾客页收到人工消息，店铺开关开启时，新问题会再次触发自动答复。 |
| 店铺设置 | 关闭自动接待后询问「大号多大」。重新开启自动接待并保存政策后询问「怎么退货」 | 关闭期间只保存顾客消息。新退货咨询使用保存的政策版本。 |

在工作台输入 `.env` 中 `BUSSINESS_AGENT_DEMO_STAFF_TOKEN` 的值登录。令牌只保存在当前页面内存中，刷新后需要重新输入。坐席只看到 `BUSSINESS_AGENT_DEMO_STAFF_SHOP_ID` 指定的店铺，默认是 `demo-shop`。记忆录入和坐席 API 的 PowerShell 示例见手册的阶段 3。 [开发手册](./agent.md)

### 试用商品知识库

1. 在 `/desk` 从左侧进入「商品知识库」，点「新增商品」。填入链接、商品名和已确认的商品资料，再点「AI 生成问答」。核对问题、关键词和答复后，先预览再发布。没有配置模型时，也可手动添加问答。
2. 在同一个 `/demo/chat` 会话按完整商品名提问，例如「轻羽背包多重？」。再发送「切换到远行背包」，问「那这款多重？」。可以同时发两件商品的完整名称来比较重量。
3. 回到工作台修改 B 的问答并发布新版。重新询问 B，应使用新版资料。工作台「会话与日志」中的发送记录显示引用版本。

微信小店自动读取需要把授权的商品读取令牌放进服务端 `.env` 的 `BUSSINESS_AGENT_WECHAT_CATALOG_ACCESS_TOKEN`，并将 `BUSSINESS_AGENT_WECHAT_CATALOG_SHOP_ID` 设为当前演示坐席所在的本地店铺。重启后点「从微信小店读取」，链接中没有商品 ID 时可从商家后台取得并填写。其他链接可保存为商家手动录入资料的来源。 [微信小店商品接口](https://developers.weixin.qq.com/doc/store/shop/API/channels-shop-product/shop/api_getproduct.html)

「AI 生成问答」使用 `.env` 中的现有模型配置，和聊天自动接待的开关分别生效。答复草稿取自对应的商品资料原文，点击「发布资料」后才应用到自动回复。

## 微信客服文本渠道

先在企业微信开通「微信客服」，把一个测试客服账号设为通过 API 管理。该客服账号有自己的 `open_kfid` 和「微信客服」使用的 Secret。应用部署后需要一个企业微信能访问的 HTTPS 回调入口。 [微信客服 API 概述](https://s.apifox.cn/apidoc/docs-site/406014/doc-417793)

在 Windows PowerShell 的项目目录安装微信客服所需的加解密依赖。

```powershell
conda activate BussinessAgent
python -m pip install -e ".[wechat-kf]"
```

在服务端 `.env` 配置 [模板](./.env.example) 中的 `BUSSINESS_AGENT_WECHAT_KF_*`。`ENABLED` 改为 `true`，`SHOP_ID` 填与工作台一致的本地店铺 ID，`CORP_ID`、`OPEN_KFID`、`SECRET` 使用已授权账号的值。管理员配置的 `Token` 和 `EncodingAESKey` 分别对应 `CALLBACK_TOKEN` 和 `ENCODING_AES_KEY`。重启服务后，在企业微信将回调配置到部署域名下的 `/api/v1/channels/wechat-kf/callback`。

先在该店铺的 `/desk` 发布一款商品问答，并开启自动接待。用微信打开测试客服链接，发送包含**商品全名和已配置问答关键词**的一句咨询。核对买家在原会话收件、工作台出现同一条微信客服会话，以及发送记录显示「平台已受理」。重复通知时核对同一平台消息只生成一条回复任务。本轮渠道覆盖顾客文本和已发布商品问答。查单、退货和主动请求人工的咨询进入待人工，人工回复在平台处理。 [读取消息](https://s.apifox.cn/apidoc/docs-site/406014/api-10061677) · [发送消息与窗口限制](https://s.apifox.cn/apidoc/docs-site/406014/api-10061678/)

工作台可以暂停或恢复本系统的自动接待。平台有人接待或会话结束时会暂停本地自动回复；恢复自动接待前先确认平台会话处在允许 API 回复的状态。发送结果以平台回执与事件为准，顾客收件需要在买家侧验证。当前接入处于静态检查阶段，平台账号联调和隔离接口测试待执行。

### 开启模型模式

[`.env.example`](./.env.example) 提供魔搭社区 API-Inference 的 DeepSeek 演示配置。把自己的魔搭访问令牌填入 `.env` 的 `BUSSINESS_AGENT_MODEL_API_KEY`，可先单独验证模型决策。

```powershell
python -X utf8 -m agent.model_client "大号多大" --product-id demo-b
```

收到含 `reply` 的决策后，在启动 FastAPI 的 PowerShell 中设置 `$env:BUSSINESS_AGENT_ENABLE_MODEL = 'true'` 并重启。普通问题可在聊天页发送「想了解大号的长宽尺寸」验证模型到发送队列的链路。代理绕过和超时配置也在 [`.env.example`](./.env.example) 中说明。

### 在独立网页中加载客服

把下面这行加入项目 `.env`，再重启 FastAPI。当前支持两家演示店铺，示例将 `demo-site` 绑定到 `demo-shop`。

```dotenv
BUSSINESS_AGENT_WIDGET_SITES='{"demo-site":{"shop_id":"demo-shop","origins":["http://127.0.0.1:8001"]}}'
```

在独立静态目录创建 `index.html`，放入下面的内容。启动静态站点时使用这个目录，避免把项目根目录及 `.env` 提供给静态服务。

```html
<!doctype html>
<meta charset="utf-8">
<title>店铺客服演示</title>
<div id="shop-chat"></div>
<script defer src="http://127.0.0.1:8000/static/widget.js" data-site-key="demo-site"></script>
```

在该静态目录打开 PowerShell 并运行 `python -m http.server 8001 --bind 127.0.0.1`。访问 [店铺测试网页](http://127.0.0.1:8001)，在嵌入框发送「大号多大」，再在 [商家工作台](http://127.0.0.1:8000/desk) 接管并回复。顾客应在同一个嵌入框收到人工消息。嵌入来源精确匹配协议、主机和端口，使用 `localhost` 访问时需单独加入该来源。 [CSP 规范](https://w3c.github.io/webappsec-csp/#directive-frame-ancestors)

## 代码从哪里看

```text
顾客聊天页 → FastAPI 入站 → PostgreSQL 保存消息并去重
                                ↓
                      规则或 LangGraph 决策
                                ↓
                      业务事实复核与发送入队
                                ↓
                      本地派发与顾客页面轮询
```

| 路径 | 负责什么 |
| --- | --- |
| [`server/`](./server/) 和 [`routes/`](./routes/) | FastAPI 入口、聊天接口、后台任务和坐席权限。 |
| [`database/`](./database/) | PostgreSQL 表、事务、会话范围校验和 SQLite 迁移脚本。 |
| [`agent/`](./agent/) | LangGraph、提示词、检索、工具参数和模型客户端。 |
| [`memory/`](./memory/) | 会话引用识别和本地人工记忆录入。 |
| [`web/`](./web/) | Jinja2 顾客页、嵌入安装脚本、商家工作台及轮询逻辑。 |
| [`tests/`](./tests/) | 离线校验和 PostgreSQL 集成用例。 |

`messages` 保存会话原文，`agent_turns` 保存模型决策和交接原因，`delivery_tasks` 保存发送任务。可通过 `trigger_message_id` 从一条顾客消息追到决策与发送结果。`customer_product_notes` 保存人工确认的商品记忆及来源。

`shop_settings` 保存自动接待开关。`shop_policies` 保存当前退货政策，`shop_policy_versions` 保留历次修订、更新时间和坐席。启动时自动创建新表和必要字段。

## 验收记录

- **2026-12-05 阶段 2**通过 48 项离线用例和 22 项 PostgreSQL 集成用例。用例使用模型替身，覆盖跨店隔离、重复提交、截止时间和重启续跑等场景。
- **真实模型**有用户反馈魔搭独立调用跑通。2026-12-05 本地端到端试聊因 TLS 握手中断进入待人工，真实回复与发送回执待复测。
- **2026-12-05 阶段 3 手动验收**由用户确认完成。坐席接管后可输入并发送人工回复，顾客在原会话收到回复，交回后新消息恢复自动答复，关闭店铺自动接待后新顾客消息仍入库且不触发自动回复。
- **2026-12-05 自动化回归**执行 `python -m pytest -q --tb=line`，81 项全部通过，耗时 23.86 秒。覆盖 PostgreSQL 跨店隔离、商品记忆、接管与人工回复、店铺开关和退货政策版本。模型路径使用替身。
- **2026-12-05 阶段 4 第 1 步**用户确认本地嵌入收发跑通，同一插件会话的自动回复和人工回复均有本地 `sent` 记录。`python -m pytest -q --tb=line tests/test_widget.py` 的 4 项集成用例全部通过，耗时 3.03 秒，覆盖嵌入来源、会话凭证隔离与过期、访客订单权限，以及人工回复回到原会话。

```powershell
python -m pytest -q --tb=line tests/test_model_client.py tests/test_graph.py tests/test_tools.py tests/test_retrieval.py tests/test_agent_decision.py
python -m pytest -q --tb=line tests/test_delivery.py tests/test_postgresql.py tests/test_handoff.py tests/test_desk.py
python -m pytest -q --tb=line tests/test_widget.py
python -m pytest -q --tb=line tests/test_catalog.py tests/test_delivery.py::test_product_switch_applies_to_follow_up_in_the_same_conversation
```

后三条命令需要运行中的 PostgreSQL，并在 `.env` 中配置 `BUSSINESS_AGENT_TEST_DATABASE_URL`。测试账号需要创建临时 schema 的权限。

[分阶段开发和验收](./agent.md) · [系统框架和旧数据迁移](./docs/项目框架与分步开发.md)
