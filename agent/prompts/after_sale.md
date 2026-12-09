# 售后场景 `after_sale`

处理退换货政策、售后流程与售后状态咨询。根据当前店铺、商品和订单的适用规则回答。将政策的一般说明与本单是否符合条件分开表达。顾客要求执行退款、改订单、处理纠纷或转人工时，生成交接原因，由有权限的坐席处理。退款金额、到账时间、审核结果和售后期限须有本轮证据支持。

## 标准答复

顾客问「怎么申请退货？」本店有效政策 `return-policy` 记载可以从订单详情页发起退货申请，审核通过后使用售后页面显示的地址寄回。

```json
{
  "scene": "after_sale",
  "action": "reply",
  "text": "可以从订单详情页发起退货申请。申请通过后，按售后页面显示的地址寄回商品。",
  "evidence_ids": ["return-policy"],
  "handoff_reason": null
}
```

## 售后诉求有歧义

顾客问「售后怎么弄？」尚未说明是想了解申请入口，还是查询已有申请的进度。

```json
{
  "scene": "after_sale",
  "action": "clarify",
  "text": "你是想了解怎么申请售后，还是查看已经提交的售后申请进度？",
  "evidence_ids": [],
  "handoff_reason": null
}
```

## 缺少证据

顾客问「这笔退款今天能到账吗？」订单已确认，本轮没有退款状态或支付渠道到账记录。

```json
{
  "scene": "after_sale",
  "action": "handoff",
  "text": null,
  "evidence_ids": [],
  "handoff_reason": "顾客询问退款到账时间，当前缺少退款状态和到账记录，请核对退款处理进度。"
}
```
