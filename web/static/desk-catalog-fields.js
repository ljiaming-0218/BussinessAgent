"use strict";

const skuBasicFields = [
    ["sku_id", "SKU 编号", "text", true], ["name", "规格名称", "text", true],
    ["price_fen", "标价（元）", "money"], ["color", "颜色"], ["pack_count", "包装件数", "int"],
    ["material", "材质"], ["capacity_ml", "容量（ml）", "decimal"], ["load_kg", "承重（kg）", "decimal"],
];
const skuMoreFields = [];
for (const [prefix, label] of [["outer_cm", "外部"], ["inner_cm", "内部"], ["folded_cm", "折叠"]]) {
    for (const [axis, name] of [["length", "长"], ["width", "宽"], ["height", "高"], ["diameter", "直径"]]) {
        skuMoreFields.push([`${prefix}.${axis}`, `${label}${name}（cm）`, "decimal"]);
    }
}
skuMoreFields.push(["temperature_min_c", "最低耐温（℃）", "decimal"], ["temperature_max_c", "最高耐温（℃）", "decimal"],
    ["machine_washable", "可机洗", "bool"], ["microwave_safe", "可用微波炉", "bool"],
    ["dishwasher_safe", "可用洗碗机", "bool"], ["installation_notes", "安装限制"], ["usage_scenarios", "适用场景（顿号分隔）", "list"]);
const tradeFields = [
    ["condition", "成色", [["", "未配置"], ["new_unopened", "全新未拆"], ["new", "全新"], ["factory_surplus", "工厂尾单"], ["minor_defect", "微瑕"], ["used", "二手"]]],
    ["condition_notes", "成色补充说明"], ["free_shipping", "默认地区包邮", "bool"],
    ["base_shipping_fen", "基础邮费（元）", "money"], ["courier", "默认快递"], ["dispatch_cutoff", "截单时间（北京时间）", "time"],
    ["bargain.mode", "议价方式", [["human_only", "人工处理（默认）"], ["fixed_price", "一口价不议价"], ["rules", "按已配置条件处理"]]],
];
const regionFields = [["region", "地区", "text", true], ["action", "处理方式", [["surcharge", "补邮费"], ["no_delivery", "不发货"]]], ["surcharge_fen", "补邮费（元）", "money"]];
const floorFields = [["sku_id", "关联 SKU 编号", "text", true], ["minimum_price_fen", "内部最低单价（元）", "money", true]];
const discountFields = [["sku_id", "关联 SKU 编号", "text", true], ["min_quantity", "起购数量", "int", true], ["unit_price_fen", "优惠单价（元）", "money", true]];
let catalogBatchDraft = null;
let catalogVisionDraft = null;

function fieldValue(data, key) { return key.split(".").reduce((value, part) => value?.[part], data); }
function moneyText(value) { return value === null || value === undefined ? "" : (value / 100).toFixed(2); }

function catalogField(definition, data) {
    const [key, title, kind = "text", required = false] = definition;
    const label = element("label", "", title);
    const choices = kind === "bool" ? [["", "未知"], ["true", "是"], ["false", "否"]] : Array.isArray(kind) ? kind : null;
    const input = document.createElement(choices ? "select" : "input");
    input.dataset.field = key;
    input.dataset.kind = Array.isArray(kind) ? "choice" : kind;
    const value = fieldValue(data, key);
    if (choices) for (const [id, text] of choices) {
        const option = element("option", "", text); option.value = id; input.append(option);
    }
    else {
        input.type = kind === "time" ? "time" : ["decimal", "int"].includes(kind) ? "number" : "text";
        input.step = kind === "int" ? "1" : "any";
        if (kind === "money") input.inputMode = "decimal";
        input.maxLength = kind === "text" ? 480 : 120;
    }
    input.required = required;
    input.value = kind === "money" ? moneyText(value) : kind === "list" ? (value ?? []).join("、") : String(value ?? "");
    label.append(input);
    return label;
}

function readCatalogField(input) {
    const text = input.value.trim();
    if (input.dataset.kind === "list") return text ? text.split(/[、,，]+/).map((word) => word.trim()).filter(Boolean) : [];
    if (!text) return null;
    if (input.dataset.kind === "bool") return text === "true";
    if (input.dataset.kind === "money") {
        if (!/^\d+(\.\d{1,2})?$/.test(text)) throw new Error("金额请填非负数字，最多两位小数。");
        const [yuan, cents = ""] = text.split(".");
        const value = Number(yuan) * 100 + Number(cents.padEnd(2, "0"));
        if (!Number.isSafeInteger(value) || value > 100000000) throw new Error("金额不能超过 100 万元。");
        return value;
    }
    if (input.dataset.kind === "int") {
        if (!/^\d+$/.test(text) || !Number.isSafeInteger(Number(text))) throw new Error("件数与数量必须为非负整数。");
        return Number(text);
    }
    return text;
}

function readCatalogRow(row) {
    const data = JSON.parse(row.dataset.base ?? "{}");
    for (const input of row.querySelectorAll("[data-field]")) {
        const path = input.dataset.field.split(".");
        if (path.length === 1) data[path[0]] = readCatalogField(input);
        else { data[path[0]] ??= {}; data[path[0]][path[1]] = readCatalogField(input); }
    }
    for (const key of ["outer_cm", "inner_cm", "folded_cm"]) {
        if (data[key] && Object.values(data[key]).every((value) => value === null)) data[key] = null;
    }
    return data;
}

function catalogRow(container, definitions, data = {}, title = "规则") {
    const target = byId(container);
    const limit = container === "catalog-regions" ? 50 : 100;
    if (target.childElementCount >= limit) throw new Error(`最多添加 ${limit} 条。`);
    const row = element("div", "catalog-data-row");
    row.dataset.base = JSON.stringify(data);
    const heading = element("div", "section-heading");
    heading.append(element("h3", "", title));
    const remove = element("button", "button small", "移除"); remove.type = "button";
    remove.addEventListener("click", () => { row.remove(); clearCatalogPreview(); });
    heading.append(remove); row.append(heading);
    const grid = element("div", "catalog-field-grid");
    for (const definition of definitions) grid.append(catalogField(definition, data));
    row.append(grid); target.append(row);
    return row;
}

function addCatalogSku(data = {}) {
    const row = catalogRow("catalog-skus", skuBasicFields, data, "商品规格");
    const details = element("details"); details.append(element("summary", "", "尺寸、使用条件与来源"));
    const grid = element("div", "catalog-field-grid");
    for (const definition of skuMoreFields) grid.append(catalogField(definition, data));
    details.append(grid);
    for (const source of data.image_evidence ?? []) details.append(element("p", "subtle", `图片 ${source.image_id} · ${source.region ?? "原图"}：${source.excerpt}`));
    row.append(details);
}

function catalogSyncBargain() {
    const active = byId("catalog-trade-fields").querySelector('[data-field="bargain.mode"]').value === "rules";
    byId("catalog-bargain-fields").hidden = !active;
    byId("catalog-bargain-fields").disabled = !active;
}

function catalogSetStructured(item) {
    byId("catalog-skus").replaceChildren();
    for (const sku of item?.skus ?? []) addCatalogSku(sku);
    const trade = item?.trade_rules ?? {bargain: {mode: "human_only"}};
    const fields = byId("catalog-trade-fields"); fields.replaceChildren(); fields.dataset.base = JSON.stringify(trade);
    for (const definition of tradeFields) fields.append(catalogField(definition, trade));
    byId("catalog-regions").replaceChildren(); byId("catalog-floors").replaceChildren(); byId("catalog-discounts").replaceChildren();
    for (const rule of trade.regional_shipping ?? []) catalogRow("catalog-regions", regionFields, rule, "地区规则");
    for (const rule of trade.bargain?.minimum_prices ?? []) catalogRow("catalog-floors", floorFields, rule, "内部底线");
    for (const rule of trade.bargain?.quantity_discounts ?? []) catalogRow("catalog-discounts", discountFields, rule, "多件优惠");
    fields.querySelector('[data-field="bargain.mode"]').addEventListener("change", catalogSyncBargain);
    catalogSyncBargain(); clearCatalogVision();
}

function catalogReadStructured() {
    const skus = [...byId("catalog-skus").children].map((row) => {
        const data = readCatalogRow(row);
        const before = JSON.parse(row.dataset.base);
        if (JSON.stringify(data) !== JSON.stringify(before)) data.image_evidence = [];
        return data;
    });
    const trade = readCatalogRow(byId("catalog-trade-fields"));
    trade.regional_shipping = [...byId("catalog-regions").children].map(readCatalogRow);
    const mode = trade.bargain.mode;
    trade.bargain = {mode,
        minimum_prices: mode === "rules" ? [...byId("catalog-floors").children].map(readCatalogRow) : [],
        quantity_discounts: mode === "rules" ? [...byId("catalog-discounts").children].map(readCatalogRow) : []};
    return {skus, trade_rules: trade};
}

function structuredSummary(payload) {
    const section = element("div", "catalog-summary");
    section.append(element("h3", "", `${payload.skus.length} 个 SKU`));
    for (const sku of payload.skus) {
        const dimensions = Object.entries(sku.outer_cm ?? {}).filter(([, value]) => value !== null).map(([, value]) => value).join(" × ");
        section.append(element("p", "", `${sku.name}（${sku.sku_id}） · ${sku.price_fen === null ? "价格未知" : `${moneyText(sku.price_fen)} 元`}${dimensions ? ` · 外部 ${dimensions} cm` : ""}${sku.material ? ` · ${sku.material}` : ""}`));
    }
    const trade = payload.trade_rules;
    section.append(element("p", "", `默认地区：${trade.free_shipping === null ? "邮费未配置" : trade.free_shipping ? "包邮" : "不包邮"}；快递：${trade.courier ?? "未配置"}；截单：${trade.dispatch_cutoff ?? "未配置"}`));
    for (const rule of trade.regional_shipping) section.append(element("p", "", `${rule.region}：${rule.action === "no_delivery" ? "不发货" : `补邮费 ${moneyText(rule.surcharge_fen)} 元`}`));
    section.append(element("p", "", `议价：${{human_only: "人工处理", fixed_price: "一口价", rules: "按配置规则"}[trade.bargain.mode]}`));
    for (const rule of trade.bargain.minimum_prices) section.append(element("p", "", `内部底线 ${rule.sku_id}：${moneyText(rule.minimum_price_fen)} 元`));
    for (const rule of trade.bargain.quantity_discounts) section.append(element("p", "", `${rule.sku_id} 满 ${rule.min_quantity} 件：每件 ${moneyText(rule.unit_price_fen)} 元`));
    return section;
}

for (const [id, add] of [["catalog-add-sku", () => addCatalogSku()], ["catalog-add-region", () => catalogRow("catalog-regions", regionFields, {}, "地区规则")],
    ["catalog-add-floor", () => catalogRow("catalog-floors", floorFields, {}, "内部底线")], ["catalog-add-discount", () => catalogRow("catalog-discounts", discountFields, {}, "多件优惠")]]) {
    byId(id).addEventListener("click", () => { try { add(); clearCatalogPreview(); } catch (error) { showStatus("catalog-status", error.message, true); } });
}

async function catalogFileRequest(path, form, timeout = 15000) {
    const requestSession = session;
    const response = await fetch(`/api/v1/desk/products/${path}`, {method: form ? "POST" : "GET", body: form,
        headers: {Authorization: `Bearer ${token}`}, cache: "no-store", signal: AbortSignal.timeout(timeout)});
    if (requestSession !== session) throw new Error("会话已变更，请重新操作。");
    if (response.status === 401) logout("令牌无效，请重新输入。");
    if (!response.ok) { const body = await response.json().catch(() => null); throw new Error(typeof body?.detail === "string" ? body.detail : "请求失败，请检查文件与配置。"); }
    return response;
}

function clearCatalogBatch() {
    catalogBatchDraft = null; byId("catalog-batch-result").hidden = true; byId("catalog-batch-publish").disabled = true;
    showStatus("catalog-batch-status");
}
byId("catalog-batch-file").addEventListener("change", clearCatalogBatch);
byId("catalog-template").addEventListener("click", async () => {
    try {
        const response = await catalogFileRequest("import-template");
        const url = URL.createObjectURL(await response.blob()); const link = element("a");
        link.href = url; link.download = "catalog-template.csv"; link.click(); setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (error) { showStatus("catalog-batch-status", error.message, true); }
});
byId("catalog-batch-preview").addEventListener("click", async () => {
    const file = byId("catalog-batch-file").files[0]; if (!file || catalogBusy) return showStatus("catalog-batch-status", "请先选择 CSV 或 XLSX。", true);
    if (file.size > 5 * 1024 * 1024) return showStatus("catalog-batch-status", "文件不能超过 5 MiB。", true);
    const requestSession = session; clearCatalogBatch(); lockCatalog(true);
    try {
        const form = new FormData(); form.append("file", file);
        const result = await (await catalogFileRequest("import-preview", form)).json();
        if (requestSession !== session) return;
        catalogBatchDraft = result;
        const box = byId("catalog-batch-result"); box.replaceChildren(element("h3", "", `${result.row_count} 行数据，${result.items.length} 件有效商品`));
        for (const item of result.items) {
            const card = element("div", "catalog-data-row");
            card.append(element("strong", "", `${item.title} · ${item.expected_version ? `更新 V${item.expected_version}` : "新建"}`),
                element("p", "subtle", item.source_url), structuredSummary(item), element("p", "", `${item.facts.length} 条问答`));
            box.append(card);
        }
        for (const error of result.errors) box.append(element("p", "feedback error", `第 ${error.row} 行 · ${error.field}：${error.message}`));
        box.hidden = false;
        showStatus("catalog-batch-status", result.can_publish ? "请核对全部商品。确认后整批发布；有版本冲突时整批撤销。" : "存在错误，本批不能发布。请修改文件后重新预览。", !result.can_publish);
    } catch (error) { if (requestSession === session) showStatus("catalog-batch-status", error.message, true); }
    finally { if (requestSession === session) { lockCatalog(false); byId("catalog-batch-publish").disabled = !catalogBatchDraft?.can_publish; } }
});
byId("catalog-batch-publish").addEventListener("click", async () => {
    if (catalogBusy || !catalogBatchDraft?.can_publish) return;
    const requestSession = session; lockCatalog(true);
    try {
        const items = await api("/desk/products/batch-publish", "POST", {items: catalogBatchDraft.items}, 30000);
        clearCatalogBatch(); showStatus("catalog-batch-status", `已发布 ${items.length} 件商品。`); await loadCatalog();
    } catch (error) {
        if (requestSession === session) { clearCatalogBatch(); showStatus("catalog-batch-status", error.detail ?? error.message ?? "发布失败，请重新预览。", true); }
    } finally { if (requestSession === session) { lockCatalog(false); byId("catalog-batch-publish").disabled = true; } }
});

function clearCatalogVision() {
    catalogVisionDraft = null; byId("catalog-vision-result").hidden = true; byId("catalog-vision-apply").hidden = true;
    showStatus("catalog-vision-status");
}
byId("catalog-vision-generate").addEventListener("click", async () => {
    if (catalogBusy || !byId("catalog-url").reportValidity() || !byId("catalog-title").reportValidity()) return;
    const files = [...byId("catalog-vision-files").files]; const urls = byId("catalog-vision-urls").value.trim().split(/\r?\n/).filter(Boolean);
    if ((files.length && urls.length) || !(files.length || urls.length)) return showStatus("catalog-vision-status", "请选择本地图片，或填写 URL，两种方式选一种。", true);
    if (files.length > 4 || urls.length > 4 || files.some((file) => file.size > 4 * 1024 * 1024)) return showStatus("catalog-vision-status", "最多 4 张图片，每张不超过 4 MiB。", true);
    const requestSession = session; clearCatalogVision(); lockCatalog(true); showStatus("catalog-vision-status", "正在解析详情图…");
    try {
        const source = {...catalogSource(), title: byId("catalog-title").value.trim()}; let result;
        if (files.length) {
            const form = new FormData(); for (const [key, value] of Object.entries(source)) if (value !== null) form.append(key, value);
            for (const file of files) form.append("images", file);
            result = await (await catalogFileRequest("vision-draft/upload", form, 125000)).json();
        } else result = await api("/desk/products/vision-draft", "POST", {...source, image_urls: urls}, 125000);
        if (requestSession !== session) return;
        catalogVisionDraft = {result, source};
        const box = byId("catalog-vision-result"); box.replaceChildren(element("h3", "", `${result.draft.skus.length} 个规格，${result.draft.facts.length} 条问答草稿`));
        for (const message of result.warnings) box.append(element("p", "subtle", message));
        for (const sku of result.draft.skus) for (const ref of sku.image_evidence) box.append(element("p", "", `${sku.name} · 图片 ${ref.image_id} · ${ref.region ?? "原图"}：${ref.excerpt}`));
        for (const fact of result.draft.facts) box.append(element("p", "", `${fact.question} ${fact.text}（图片 ${fact.image_evidence[0]?.image_id}）`));
        box.hidden = false; byId("catalog-vision-apply").hidden = false;
        showStatus("catalog-vision-status", "请对照原图核对。填入将替换当前规格与问答，交易规则保留。");
    } catch (error) { if (requestSession === session) showStatus("catalog-vision-status", typeof error.detail === "string" ? error.detail : error.message, true); }
    finally { if (requestSession === session) lockCatalog(false); }
});
byId("catalog-vision-apply").addEventListener("click", () => {
    if (!catalogVisionDraft || catalogBusy) return;
    const {result, source} = catalogVisionDraft;
    if (byId("catalog-url").value.trim() !== source.source_url || byId("catalog-title").value.trim() !== source.title) return showStatus("catalog-vision-status", "商品信息已改变，请重新解析。", true);
    try {
        const trade = catalogReadStructured().trade_rules; const text = byId("catalog-source-text").value;
        setCatalogEditor({...result.draft, trade_rules: trade, source_text: text}, result.expected_version);
        showStatus("catalog-status", "草稿已填入，请检查规格、内部议价关联和问答后预览发布。");
    } catch (error) { showStatus("catalog-vision-status", error.message, true); }
});
