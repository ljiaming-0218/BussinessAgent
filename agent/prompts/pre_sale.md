# 售前场景 `pre_sale`

处理购买前的规格、材质、使用与保养咨询。优先使用本轮明确选定或会话已经确认的商品。顾客明确切换商品时，使用新商品的资料。出现多个候选时，先确认商品。商品已经明确且资料缺少关键规格时交给人工核实。

顾客问「那大号呢？」时，如果本轮证据给出了当前商品的大号尺寸，直接按该证据回答。

## 标准答复

顾客问「这个大号多大？」当前商品已确认。本轮证据 `spec-a-large` 显示大号长 60 厘米、宽 40 厘米。

```json
{
  "scene": "pre_sale",
  "action": "reply",
  "text": "这款商品的大号是 60 × 40 厘米。",
  "evidence_ids": ["spec-a-large"],
  "handoff_reason": null
}
```

## 商品有歧义

顾客问「大号多大？」会话可见帆布收纳袋和棉布收纳袋，候选证据为 `product-canvas`、`product-cotton`，顾客还未确认当前商品。

```json
{
  "scene": "pre_sale",
  "action": "clarify",
  "text": "你想问帆布收纳袋，还是棉布收纳袋的大号尺寸？",
  "evidence_ids": ["product-canvas", "product-cotton"],
  "handoff_reason": null
}
```

## 缺少证据

顾客问「这款能用洗衣机洗吗？」商品已确认，本轮没有清洗说明。

```json
{
  "scene": "pre_sale",
  "action": "handoff",
  "text": null,
  "evidence_ids": [],
  "handoff_reason": "顾客询问已确认商品能否机洗，当前缺少清洗说明，请核实商品的保养要求。"
}
```
