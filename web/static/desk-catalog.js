"use strict";

const catalogLimit = 20;
const catalogInputs = ["catalog-url", "catalog-wechat-id"];
let catalogOffset = 0;
let catalogVersion = 0;
let catalogProductId = null;
let catalogPayload = null;
let catalogListRequest = 0;
let catalogBusy = false;

function clearCatalogPreview() {
    catalogPayload = null;
    byId("catalog-preview").hidden = true;
    byId("catalog-preview-content").replaceChildren();
    byId("catalog-publish").disabled = true;
}

function addCatalogFact(fact = {aliases: [], text: ""}, generated = false) {
    const list = byId("catalog-facts");
    if (list.childElementCount >= 20) return showStatus("catalog-status", "每件商品最多可发布 20 条问答。", true);
    const fragment = byId("catalog-fact-template").content.cloneNode(true);
    fragment.firstElementChild.dataset.imported = String(Boolean(fact.imported));
    fragment.firstElementChild.dataset.generated = String(generated);
    fragment.firstElementChild.dataset.originalText = fact.text;
    fragment.firstElementChild.dataset.imageEvidence = JSON.stringify(fact.image_evidence ?? []);
    fragment.querySelector(".fact-question").value = fact.question ?? "";
    fragment.querySelector(".fact-aliases").value = fact.aliases.join("、");
    fragment.querySelector(".fact-text").value = fact.text;
    list.append(fragment);
}

function setCatalogEditor(item = null, version = item?.version ?? 0) {
    catalogVersion = version;
    catalogProductId = item?.product_id ?? null;
    byId("catalog-form").reset();
    byId("catalog-url").value = item?.source_url ?? "";
    byId("catalog-wechat-id").value = item?.wechat_product_id ?? "";
    for (const id of catalogInputs) byId(id).readOnly = version > 0;
    byId("catalog-title").value = item?.title ?? "";
    byId("catalog-source-text").value = item?.source_text ?? "";
    byId("catalog-heading").textContent = version ? "编辑商品" : "新增商品";
    byId("catalog-version").textContent = version ? `已发布 V${version}` : "";
    byId("catalog-facts").replaceChildren();
    if (item?.facts.length) item.facts.forEach((fact) => addCatalogFact(fact));
    byId("catalog-editor").hidden = false;
    for (const row of byId("catalog-products").querySelectorAll("button")) {
        row.setAttribute("aria-pressed", String(row.dataset.productId === catalogProductId));
        row.closest("tr").classList.toggle("selected", row.dataset.productId === catalogProductId);
    }
    clearCatalogPreview();
    showStatus("catalog-status");
}

function lockCatalog(busy) {
    catalogBusy = busy;
    for (const control of byId("catalog-view").querySelectorAll("button, input, textarea")) {
        if (control.matches("#catalog-previous, #catalog-next")) continue;
        control.disabled = busy;
    }
    byId("catalog-publish").disabled = busy || !catalogPayload;
}

function resetCatalog() {
    catalogListRequest += 1;
    catalogOffset = 0;
    byId("catalog-products").replaceChildren();
    byId("catalog-pager").hidden = true;
    showStatus("catalog-list-status");
    byId("catalog-list-status").hidden = true;
    setCatalogEditor();
    byId("catalog-editor").hidden = true;
    lockCatalog(false);
}

async function loadCatalog() {
    const request = ++catalogListRequest;
    const requestSession = session;
    try {
        const page = await api(`/desk/products?limit=${catalogLimit}&offset=${catalogOffset}`);
        if (request !== catalogListRequest) return;
        const rows = page.items.map((item) => {
            const row = element("tr", catalogProductId === item.product_id ? "selected" : "");
            const action = element("td");
            const button = element("button", "link-button", "编辑");
            button.type = "button";
            button.dataset.productId = item.product_id;
            button.setAttribute("aria-label", `编辑${item.title}`);
            button.setAttribute("aria-pressed", String(catalogProductId === item.product_id));
            button.addEventListener("click", () => {
                if (catalogBusy) return;
                setCatalogEditor(item);
                byId("catalog-title").focus({preventScroll: true});
            });
            action.append(button);
            row.append(element("td", "product-title", item.title), element("td", "", item.facts.length),
                element("td", "catalog-table-version", `V${item.version}`), action);
            return row;
        });
        byId("catalog-products").replaceChildren(...rows);
        byId("catalog-previous").disabled = catalogOffset === 0;
        byId("catalog-next").disabled = !page.has_more;
        byId("catalog-pager").hidden = catalogOffset === 0 && !page.has_more;
        byId("catalog-list-status").hidden = rows.length > 0;
        showStatus("catalog-list-status", rows.length ? "" : "暂无已发布商品。点击「新增商品」开始。");
    } catch (error) {
        if (requestSession === session && request === catalogListRequest) {
            byId("catalog-list-status").hidden = false;
            showStatus("catalog-list-status", errorText(error), true);
        }
    }
}

function catalogSource() {
    return {
        source_url: byId("catalog-url").value.trim(),
        wechat_product_id: byId("catalog-wechat-id").value.trim() || null,
    };
}

byId("catalog-new").addEventListener("click", () => {
    setCatalogEditor();
    byId("catalog-url").focus();
});
byId("catalog-previous").addEventListener("click", () => {
    if (catalogBusy) return;
    catalogOffset = Math.max(0, catalogOffset - catalogLimit);
    void loadCatalog();
});
byId("catalog-next").addEventListener("click", () => {
    if (catalogBusy) return;
    catalogOffset += catalogLimit;
    void loadCatalog();
});
byId("catalog-add-fact").addEventListener("click", () => { addCatalogFact(); clearCatalogPreview(); });
byId("catalog-facts").addEventListener("click", (event) => {
    const button = event.target.closest("[data-remove-fact]");
    if (!button) return;
    button.closest(".catalog-fact").remove();
    clearCatalogPreview();
});
byId("catalog-form").addEventListener("input", (event) => {
    const fact = event.target.closest(".catalog-fact");
    if (fact) {
        fact.dataset.imported = "false";
        fact.dataset.generated = "false";
    }
    if (event.target.id === "catalog-source-text" || event.target.id === "catalog-title") {
        const generated = byId("catalog-facts").querySelectorAll('[data-generated="true"]');
        if (generated.length) {
            for (const row of generated) row.remove();
            showStatus("catalog-status", "资料已变更，可以重新生成问答。");
        }
    }
    clearCatalogPreview();
});

byId("catalog-import").addEventListener("click", async () => {
    if (!byId("catalog-url").reportValidity() || !byId("catalog-wechat-id").reportValidity()) return;
    const source = catalogSource();
    const productId = source.wechat_product_id ?? new URL(source.source_url).searchParams.get("product_id");
    if (!productId) return showStatus("catalog-status", "请填写微信小店商品 ID，或手动录入商品资料。", true);
    const requestSession = session;
    lockCatalog(true);
    showStatus("catalog-status", "正在读取商品…");
    try {
        const result = await api("/desk/products/preview", "POST", {...source, wechat_product_id: productId});
        setCatalogEditor(result.draft, result.expected_version);
        showStatus("catalog-status", "已读取商品，请核对并补充问答，再点击预览。");
    } catch (error) {
        if (requestSession === session) {
            const message = error.status === 503 ? "当前店铺未配置微信小店商品读取权限，可手动录入。" : errorText(error);
            showStatus("catalog-status", message, true);
        }
    } finally {
        if (requestSession === session) lockCatalog(false);
    }
});

function readCatalogFact(row) {
    return {
        aliases: row.querySelector(".fact-aliases").value.split(/[、,，]+/).map((value) => value.trim()).filter(Boolean),
        question: row.querySelector(".fact-question").value.trim() || null,
        text: row.querySelector(".fact-text").value.trim(),
        imported: row.dataset.imported === "true",
        image_evidence: row.querySelector(".fact-text").value.trim() === row.dataset.originalText
            ? JSON.parse(row.dataset.imageEvidence ?? "[]") : [],
    };
}

byId("catalog-generate").addEventListener("click", async () => {
    const title = byId("catalog-title").value.trim();
    const sourceText = byId("catalog-source-text").value.trim();
    if (title.length < 2 || sourceText.length < 2) return showStatus("catalog-status", "先填写商品名称和商品资料。", true);
    const requestSession = session;
    clearCatalogPreview();
    lockCatalog(true);
    showStatus("catalog-status", "正在根据商品资料生成问答…");
    try {
        const result = await api("/desk/products/generate-faq", "POST", {title, source_text: sourceText}, 125000);
        if (!result.facts.length) return showStatus("catalog-status", "资料中没有足够明确的内容。补充规格或使用说明后再试。", true);
        const target = byId("catalog-facts");
        const retained = [...target.children].filter((row) => {
            const fact = readCatalogFact(row);
            return row.dataset.generated !== "true" && !fact.imported && (fact.question || fact.text || fact.aliases.length);
        });
        const aliases = new Set(retained.flatMap((row) => readCatalogFact(row).aliases));
        const generated = result.facts.filter((fact) => !fact.aliases.some((alias) => aliases.has(alias)))
            .slice(0, Math.max(0, 20 - retained.length));
        if (!generated.length) return showStatus("catalog-status", "已有同类问答，或问答数量已满。");
        target.replaceChildren(...retained);
        for (const fact of generated) addCatalogFact(fact, true);
        showStatus("catalog-status", `已填入 ${generated.length} 条问答草稿。请核对后预览。`);
    } catch (error) {
        if (requestSession === session) showStatus("catalog-status", typeof error.detail === "string" ? error.detail : errorText(error), true);
    } finally {
        if (requestSession === session) lockCatalog(false);
    }
});

byId("catalog-form").addEventListener("submit", (event) => {
    event.preventDefault();
    if (catalogBusy) return;
    const facts = [...byId("catalog-facts").children].map(readCatalogFact);
    if (!facts.length || facts.some((fact) => !fact.text || !fact.aliases.length || fact.aliases.length > 10 || fact.aliases.some((word) => word.length > 60))) {
        return showStatus("catalog-status", "每条问答需要回复内容和 1 至 10 个关键词。", true);
    }
    catalogPayload = {...catalogSource(), title: byId("catalog-title").value.trim(),
        source_text: byId("catalog-source-text").value.trim(), facts, expected_version: catalogVersion};
    const list = element("ul");
    for (const fact of facts) list.append(element("li", "", `${fact.question ?? fact.aliases.join("、")} ${fact.text}`));
    byId("catalog-preview-content").replaceChildren(
        element("strong", "", catalogPayload.title), element("p", "subtle", catalogPayload.source_url), list,
    );
    byId("catalog-preview").hidden = false;
    byId("catalog-publish").disabled = false;
    byId("catalog-publish").focus();
    showStatus("catalog-status");
});

byId("catalog-publish").addEventListener("click", async () => {
    if (!catalogPayload || catalogBusy) return;
    const requestSession = session;
    lockCatalog(true);
    try {
        const item = await api("/desk/products", "POST", catalogPayload);
        setCatalogEditor(item);
        showStatus("catalog-status", `已发布 V${item.version}。试聊中可以按商品名称提问。`);
        catalogOffset = 0;
        await loadCatalog();
    } catch (error) {
        if (requestSession === session) {
            const message = error.status === 409 ? "商品已存在或版本已更新。请从列表载入最新版本。" : errorText(error);
            showStatus("catalog-status", message, true);
            if (error.status === 409) await loadCatalog();
        }
    } finally {
        if (requestSession === session) lockCatalog(false);
    }
});
