# BussinessAgent 闲鱼 Chrome / Edge 插件（Manifest V3）

## 1. 一键安装加载

1. 确认本地后端正在运行（默认 `http://127.0.0.1:8001`，可在插件弹窗内修改）。
2. 在 Chrome 或 Edge 地址栏打开 `chrome://extensions`（或 `edge://extensions`）。
3. 打开右上角 **「开发者模式」**。
4. 点击 **「加载已解压的扩展程序」**，选择目录：`D:\codexproject\BussinessAgent\extension`。
5. 点击浏览器工具栏里的 **BussinessAgent** 图标，输入工作台账号密码（默认 `admin` / `admin123456`）登录即可。

## 2. 使用流程

- **1 分钟商品建库**：打开任意闲鱼商品详情页（`goofish.com/item*`），点击右下角 **「抓取到 BussinessAgent」**，可一键调用视觉模型提取 SKU/FAQ 草稿，或快速发布基础商品资料。
- **IM 实时 Copilot 导购**：打开闲鱼网页版聊天（`goofish.com/im`），右侧会自动显示 Copilot 侧边栏：
  - 默认 **Copilot 模式**：实时展示当前商品、L1 分流标签、推荐草稿与引用证据，人工点 **「填入输入框」** 或 **「安全发送」**。
  - **知识自生长**：人工手动回复买家后，侧边栏提示一键把该回复沉淀为当前商品的新 FAQ。
  - **可选 Auto 托管**：在插件弹窗切换到 `Auto`（建议勾选“仅夜间时段”），仅对 `pre_sale_auto_safe`（纯参数）消息在 2~5s 随机延迟后自动回复，内置人工打字即时打断与站外引流敏感词硬拦截。
