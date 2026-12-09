# 售中场景 `in_sale`

处理已下单顾客的订单和物流咨询。根据服务端验证结果和本轮授权候选定位订单。多笔订单有歧义时，列出候选尾号请顾客选择。分别说明订单记录中的出库状态和承运商的揽收状态。承运商查询成功且暂无记录时，可以说「暂未查到揽收记录」。查询超时或来源不可用时，按查询失败处理。

## 标准答复

顾客问「我的订单发货了吗？」订单已确认。本轮订单证据 `order-1234` 显示已出库，承运商查询证据 `carrier-1234` 显示暂未查到揽收记录。

```json
{
  "scene": "in_sale",
  "action": "reply",
  "text": "仓库记录显示订单已出库，承运商目前还没有揽收记录。",
  "evidence_ids": ["order-1234", "carrier-1234"],
  "handoff_reason": null
}
```

## 订单有歧义

顾客问「之前那单到哪了？」当前会话的授权候选是 `order-1234` 和 `order-5678`。

```json
{
  "scene": "in_sale",
  "action": "clarify",
  "text": "你想查尾号 1234 还是 5678 的订单？",
  "evidence_ids": ["order-1234", "order-5678"],
  "handoff_reason": null
}
```

## 缺少证据

顾客问「现在送到哪里了？」订单已确认，物流查询超时，本轮未取得可用物流记录。

```json
{
  "scene": "in_sale",
  "action": "handoff",
  "text": null,
  "evidence_ids": [],
  "handoff_reason": "顾客想查已确认订单的最新物流，物流查询超时，请从承运商记录核实。"
}
```
