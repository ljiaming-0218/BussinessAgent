"use strict";

const catalogLimit = 20;
const catalogInputs = ["catalog-url"];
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
    for (const id of catalogInputs) byId(id).readOnly = version > 0;
    byId("catalog-title").value = item?.title ?? "";
    byId("catalog-source-text").value = item?.source_text ?? "";
    catalogSetStructured(item);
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
    for (const control of byId("catalog-view").querySelectorAll("button, input, textarea, select")) {
        if (control.matches("#catalog-previous, #catalog-next")) continue;
        control.disabled = busy;
    }
    byId("catalog-publish").disabled = busy || !catalogPayload;
    byId("catalog-batch-publish").disabled = busy || !catalogBatchDraft?.can_publish;
}

function resetCatalog() {
    clearCatalogBatch();
    byId("catalog-batch-file").value = "";
    catalogListRequest += 1;
    catalogOffset = 0;
    byId("catalog-products").replaceChildren();
    byId("catalog-pager").hidden = true;
    showStatus("catalog-list-status");
    byId("catalog-list-status").hidden = true;
    setCatalogEditor();
    byId("catalog-editor").hidden = true;
    if (byId("drafts-list")) byId("drafts-list").replaceChildren();
    showStatus("drafts-status");
    switchCatalogTab("kb");
    lockCatalog(false);
}

const draftPlatformLabels = {goofish: "闲鱼", "1688": "1688", taobao: "淘宝", tmall: "天猫", other: "外部"};

function formatFen(fen) {
    if (typeof fen !== "number" || !Number.isFinite(fen)) return "";
    return fen % 100 === 0 ? `¥${fen / 100}` : `¥${(fen / 100).toFixed(2).replace(/0$/, "")}`;
}

function switchCatalogTab(tab) {
    const isDrafts = tab === "drafts";
    const kbTab = byId("catalog-tab-kb");
    const draftsTab = byId("catalog-tab-drafts");
    const kbPane = byId("catalog-kb-pane");
    const draftsPane = byId("catalog-drafts-pane");
    if (!kbTab || !draftsTab || !kbPane || !draftsPane) return;
    kbTab.setAttribute("aria-selected", String(!isDrafts));
    draftsTab.setAttribute("aria-selected", String(isDrafts));
    kbPane.hidden = isDrafts;
    draftsPane.hidden = !isDrafts;
    byId("catalog-new").hidden = isDrafts;
    if (isDrafts) void loadDrafts();
}

async function loadDrafts() {
    const list = byId("drafts-list");
    if (!list) return;
    const requestSession = session;
    showStatus("drafts-status", "正在加载待上架区域…");
    try {
        const page = await api("/desk/drafts?limit=50");
        if (requestSession !== session) return;
        list.replaceChildren();
        if (!page.items.length) {
            showStatus("drafts-status", "待上架区域为空。逛非本店闲鱼 / 1688 / 淘宝时存入草稿，或在知识库点「移入待上架」。");
            return;
        }
        showStatus("drafts-status", `共 ${page.items.length} 件草稿。`);
        for (const draft of page.items) {
            const card = element("div", "draft-card");
            const top = element("div", "draft-top");
            if (draft.image_urls?.[0]) {
                const img = element("img", "draft-thumb");
                img.src = draft.image_urls[0];
                img.alt = "商品图";
                top.append(img);
            }
            const info = element("div", "draft-info");
            const meta = element("div", "draft-meta");
            meta.append(element("span", "badge", draftPlatformLabels[draft.source_platform] || draft.source_platform));
            if (draft.status === "published") meta.append(element("span", "badge sent", "已上架入库"));
            const priceLabel = formatFen(draft.price_fen);
            if (priceLabel) meta.append(element("span", "subtle", `拟售价 ${priceLabel}`));
            if (draft.cost_fen !== null && draft.cost_fen !== undefined && draft.cost_fen !== draft.price_fen) {
                meta.append(element("span", "subtle", `原价 ${formatFen(draft.cost_fen)}`));
            }
            meta.append(element("span", "subtle", `${draft.skus?.length || 0} 个规格`));
            info.append(meta, element("strong", "product-title", draft.title));
            if (draft.source_url) {
                const link = element("a", "subtle", draft.source_url);
                link.href = draft.source_url;
                link.target = "_blank";
                link.rel = "noopener";
                info.append(link);
            }
            top.append(info);

            const actions = element("div", "draft-actions");
            const publishBtn = element("button", "button primary small", "一键去闲鱼上架");
            publishBtn.type = "button";
            publishBtn.addEventListener("click", () => {
                window.open(`https://www.goofish.com/publish?ba_draft_id=${encodeURIComponent(draft.draft_id)}`, "_blank", "noopener");
            });

            const promoteToggle = element("button", "button small", "转正入知识库");
            promoteToggle.type = "button";

            const delBtn = element("button", "link-button danger-link", "删除");
            delBtn.type = "button";
            delBtn.addEventListener("click", async () => {
                if (!window.confirm(`确定删除草稿「${draft.title}」吗？`)) return;
                delBtn.disabled = true;
                try {
                    await api(`/desk/drafts/${draft.draft_id}`, "DELETE");
                    await loadDrafts();
                } catch (error) {
                    if (requestSession === session) showStatus("drafts-status", errorText(error), true);
                    delBtn.disabled = false;
                }
            });

            const promoteBox = element("div", "draft-promote-box");
            promoteBox.hidden = true;
            const urlInput = document.createElement("input");
            urlInput.type = "url";
            urlInput.placeholder = "粘贴已上架的本店闲鱼链接 https://www.goofish.com/item?id=...";
            urlInput.value = draft.published_url || "";
            const confirmPromote = element("button", "button primary small", "确认转正");
            confirmPromote.type = "button";
            confirmPromote.addEventListener("click", async () => {
                const publishedUrl = urlInput.value.trim();
                if (!/^https?:\/\//i.test(publishedUrl)) {
                    return showStatus("drafts-status", "请填写有效的本店商品链接（https://...）。", true);
                }
                confirmPromote.disabled = true;
                try {
                    const res = await api(`/desk/drafts/${draft.draft_id}/promote`, "POST", {
                        published_url: publishedUrl,
                        expected_version: 0,
                    });
                    showStatus("drafts-status", `已转正入本店知识库（V${res.product.version}）！`);
                    await Promise.all([loadDrafts(), loadCatalog()]);
                } catch (error) {
                    if (requestSession === session) showStatus("drafts-status", errorText(error), true);
                } finally {
                    confirmPromote.disabled = false;
                }
            });
            promoteBox.append(urlInput, confirmPromote);
            promoteToggle.addEventListener("click", () => {
                promoteBox.hidden = !promoteBox.hidden;
            });

            actions.append(publishBtn, promoteToggle, delBtn);
            card.append(top, actions, promoteBox);
            list.append(card);
        }
    } catch (error) {
        if (requestSession === session) showStatus("drafts-status", errorText(error), true);
    }
}

if (byId("catalog-tab-kb")) {
    byId("catalog-tab-kb").addEventListener("click", () => switchCatalogTab("kb"));
}
if (byId("catalog-tab-drafts")) {
    byId("catalog-tab-drafts").addEventListener("click", () => switchCatalogTab("drafts"));
}
if (byId("drafts-refresh")) {
    byId("drafts-refresh").addEventListener("click", () => void loadDrafts());
}

async function loadCatalog() {
    const request = ++catalogListRequest;
    const requestSession = session;
    try {
        const page = await api(`/desk/products?limit=${catalogLimit}&offset=${catalogOffset}`);
        if (request !== catalogListRequest) return;
        const rows = page.items.map((item) => {
            const row = element("tr", catalogProductId === item.product_id ? "selected" : "");
            const action = element("td", "catalog-row-actions");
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
            const moveBtn = element("button", "link-button", "移入待上架");
            moveBtn.type = "button";
            moveBtn.addEventListener("click", async () => {
                if (catalogBusy) return;
                if (!window.confirm(`把「${item.title}」移出本店知识库并放入待上架区域？`)) return;
                moveBtn.disabled = true;
                try {
                    await api(`/desk/products/${item.product_id}/move-to-drafts`, "POST", {});
                    if (catalogProductId === item.product_id) {
                        setCatalogEditor();
                        byId("catalog-editor").hidden = true;
                    }
                    await loadCatalog();
                    showStatus("catalog-list-status", `已将「${item.title}」移入待上架区域。`);
                    byId("catalog-list-status").hidden = false;
                } catch (error) {
                    if (requestSession === session) {
                        byId("catalog-list-status").hidden = false;
                        showStatus("catalog-list-status", errorText(error), true);
                    }
                    moveBtn.disabled = false;
                }
            });
            const delBtn = element("button", "link-button danger-link", "删除");
            delBtn.type = "button";
            delBtn.addEventListener("click", async () => {
                if (catalogBusy) return;
                if (!window.confirm(`确定彻底删除「${item.title}」？`)) return;
                delBtn.disabled = true;
                try {
                    await api(`/desk/products/${item.product_id}`, "DELETE");
                    if (catalogProductId === item.product_id) {
                        setCatalogEditor();
                        byId("catalog-editor").hidden = true;
                    }
                    await loadCatalog();
                } catch (error) {
                    if (requestSession === session) {
                        byId("catalog-list-status").hidden = false;
                        showStatus("catalog-list-status", errorText(error), true);
                    }
                    delBtn.disabled = false;
                }
            });
            action.append(button, moveBtn, delBtn);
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
    if (["catalog-url", "catalog-title", "catalog-vision-files", "catalog-vision-urls"].includes(event.target.id)) clearCatalogVision();
    clearCatalogPreview();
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

byId("catalog-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    if (catalogBusy) return;
    const facts = [...byId("catalog-facts").children].map(readCatalogFact);
    if (!facts.length || facts.some((fact) => !fact.text || !fact.aliases.length || fact.aliases.length > 10 || fact.aliases.some((word) => word.length > 60))) {
        return showStatus("catalog-status", "每条问答需要回复内容和 1 至 10 个关键词。", true);
    }
    const requestSession = session;
    clearCatalogPreview();
    try {
        const candidate = {...catalogSource(), title: byId("catalog-title").value.trim(),
            source_text: byId("catalog-source-text").value.trim(), facts, expected_version: catalogVersion,
            ...catalogReadStructured()};
        lockCatalog(true);
        catalogPayload = await api("/desk/products/validate", "POST", candidate);
    } catch (error) {
        if (requestSession === session) showStatus("catalog-status", typeof error.detail === "string" ? error.detail : error.status === 422 ? "规格或交易规则有误，请检查编号、价格、尺寸与议价关联。" : error.message, true);
        return;
    } finally { if (requestSession === session) lockCatalog(false); }
    if (requestSession !== session) return;
    const list = element("ul");
    for (const fact of facts) list.append(element("li", "", `${fact.question ?? fact.aliases.join("、")} ${fact.text}`));
    byId("catalog-preview-content").replaceChildren(
        element("strong", "", catalogPayload.title), element("p", "subtle", catalogPayload.source_url), structuredSummary(catalogPayload), list,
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
