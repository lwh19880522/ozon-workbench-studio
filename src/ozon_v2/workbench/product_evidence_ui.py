"""Product-scoped photo viewer shared by the supplier and upload workspaces."""

EVIDENCE_FOCUS_HTML = """
<section id="productEvidenceFocus" class="pf-work" aria-labelledby="pfHeading" hidden>
  <div class="pf-head"><div><p id="pfMode" class="pf-kicker"></p><h3 id="pfHeading"></h3></div>
    <label class="pf-select-wrap"><span>当前商品</span><select id="pfProduct" aria-label="切换当前商品"></select></label></div>
  <div class="pf-grid">
    <section class="pf-gallery" aria-label="当前商品图库">
      <div class="pf-stage" id="pfStage" tabindex="0" aria-label="图片聚焦，左右方向键切换">
        <button type="button" id="pfPrev" class="pf-peek" aria-label="上一张图片"><img alt=""><b aria-hidden="true">‹</b></button>
        <div class="pf-main-photo"><img id="pfImage" alt=""><span id="pfEmpty" role="status" hidden></span></div>
        <button type="button" id="pfNext" class="pf-peek" aria-label="下一张图片"><img alt=""><b aria-hidden="true">›</b></button>
      </div>
      <div class="pf-caption"><strong id="pfFrameName"></strong><span id="pfFrameCount"></span></div>
      <div class="pf-strip" id="pfStrip" aria-label="选择图片"></div>
    </section>
    <aside class="pf-proof"><h4 id="pfProofHeading"></h4><dl id="pfFacts"></dl><div class="pf-actions">
      <button id="pfDecision" class="primary" type="button"></button><a id="pfMedia">媒体对照 ↗</a>
      <a id="pfBatch">返回批次商品 ↗</a></div></aside>
  </div>
</section>
"""

EVIDENCE_FOCUS_CSS = """
.workspace .pf-work { margin:0 0 14px;color:var(--text-primary,#141210);background:var(--surface-glass,rgba(255,253,250,.56));border:1px solid var(--glass-border,rgba(255,255,255,.68));border-radius:var(--radius-xl,20px);overflow:hidden;min-width:0; }
.pf-work [hidden] {display:none !important}
.pf-head {display:flex;align-items:center;justify-content:space-between;gap:16px;padding:14px 18px;border-bottom:1px solid var(--border-subtle,rgba(42,32,22,.11))}
.pf-head > div {min-width:0}
.pf-work .pf-kicker {font-size:11.5px;letter-spacing:.04em;color:var(--accent,#1a5440);font-weight:740;margin:0 0 3px}
.pf-work .pf-head h3 {font-size:clamp(17px,1.5vw,22px);line-height:1.25;letter-spacing:-.025em;color:var(--text-primary,#141210);margin:0;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
.pf-select-wrap {display:grid;gap:3px;flex:0 1 220px;min-width:112px;color:var(--text-muted,#524a41);font-size:11.5px}
.pf-work .pf-select-wrap select {width:100%;min-width:0;max-width:100%;color:var(--text-primary,#141210);background:var(--surface-control,rgba(255,254,251,.78));border:1px solid var(--border-strong,rgba(42,32,22,.2));border-radius:10px;padding:5px 10px;font:inherit;font-size:12.5px}
.pf-grid {display:grid;grid-template-columns:minmax(0,1.55fr) minmax(245px,.85fr)}
.pf-gallery {min-width:0;padding:14px 16px 16px}
.pf-stage {display:grid;grid-template: minmax(0,1fr) / minmax(30px,.24fr) minmax(0,1fr) minmax(30px,.24fr);align-items:center;gap:9px;height:clamp(192px,28vh,320px);padding:10px 0;overflow:hidden;border:1px solid var(--border-subtle,rgba(42,32,22,.11));border-radius:14px;background:var(--stage-bg,#ebe5dc)}
.pf-main-photo {height:100%;min-height:0;min-width:0;display:grid;grid-template:minmax(0,1fr) / minmax(0,1fr);place-items:center;text-align:center}
.pf-main-photo img {height:100%;width:100%;min-height:0;object-fit:contain;filter:drop-shadow(0 5px 10px rgba(24,16,8,.14))}
.pf-main-photo span {color:var(--text-muted,#524a41);font-size:12px}
.pf-work .pf-peek {padding:0;position:relative;display:block;height:64%;min-width:0;border:1px solid var(--border-strong,rgba(42,32,22,.2));border-radius:10px;overflow:hidden;cursor:pointer;background:var(--surface-control,#fff);color:var(--text-primary,#141210);opacity:.78}
.pf-peek:focus-visible,.pf-peek:hover {opacity:1}
.pf-peek img {width:100%;height:100%;object-fit:cover;display:block}
.pf-peek b {position:absolute;top:50%;transform:translateY(-50%);background:var(--ink-btn,#181a1c);color:var(--ink-btn-fg,#fbf8f3);border-radius:6px;width:22px;line-height:28px;font-size:20px;font-family:Arial,sans-serif;text-align:center}
#pfPrev {margin-left:-10px} #pfNext {margin-right:-10px} #pfPrev b {right:3px} #pfNext b {left:3px}
.pf-caption {display:flex;align-items:center;justify-content:space-between;gap:10px;color:var(--text-muted,#524a41);margin:10px 0}
.pf-caption strong {color:var(--text-primary,#141210);font-size:13px}.pf-caption span {font-family:Consolas,monospace;font-size:12px}
.pf-strip {display:flex;gap:6px;overflow-x:auto;scrollbar-width:thin;scrollbar-color:var(--border-strong,rgba(42,32,22,.2)) transparent;padding:2px}
.pf-work .pf-strip button {width:55px;flex:0 0 55px;height:42px;padding:2px;background:var(--photo-bg-studio,#fff);border:1.5px solid var(--border-subtle,rgba(42,32,22,.11));border-radius:8px;overflow:hidden;cursor:pointer}
.pf-strip img {height:100%;width:100%;object-fit:cover;border-radius:5px}
.pf-work .pf-strip button[aria-pressed=true] {border:2px solid var(--accent,#1a5440);padding:1px}
.pf-proof {min-width:0;background:var(--row-tile,rgba(255,255,255,.28));border-left:1px solid var(--border-subtle,rgba(42,32,22,.11));padding:16px 18px}
.pf-proof h4 {font-size:15px;color:var(--text-primary,#141210);margin:0 0 8px}
.pf-proof dl {margin:0}.pf-proof dl > div {display:flex;align-items:baseline;justify-content:space-between;gap:12px;border-bottom:1px solid var(--border-subtle,rgba(42,32,22,.11));padding:7px 0}
.pf-proof dt {color:var(--text-secondary,#302b26);font-size:11.5px;flex-shrink:0}.pf-proof dd {color:var(--text-primary,#141210);margin:0;font-size:12.5px;text-align:right;overflow-wrap:anywhere;line-height:1.4}
.pf-actions {display:flex;align-items:center;flex-wrap:wrap;gap:8px;margin-top:14px}
.pf-work .pf-actions button {background:var(--ink-btn,#181a1c);color:var(--ink-btn-fg,#fbf8f3);border:1px solid rgba(255,255,255,.14);border-radius:10px;padding:7px 13px;cursor:pointer;font-size:12.5px;font-weight:650}
.pf-work .pf-actions a {color:var(--text-primary,#141210);font-size:12px;text-decoration:none}
.pf-work .pf-actions a:hover {color:var(--accent,#1a5440)}
.pf-work :is(button,a,select,[tabindex]):focus-visible {outline:2px solid var(--accent,#1a5440);outline-offset:2px}
@media(max-width:850px){.pf-grid{grid-template-columns:minmax(0,1.25fr) minmax(210px,.85fr)}.pf-head,.pf-proof{padding:14px}.pf-gallery{padding:11px}}
@media(max-width:650px){.pf-grid{grid-template-columns:minmax(0,1fr)}.pf-proof{border-left:0;border-top:1px solid var(--border-subtle,rgba(42,32,22,.11))}.pf-head{display:grid;gap:8px}.pf-select-wrap{display:flex;align-items:center;gap:8px}.pf-select-wrap span{white-space:nowrap}.pf-stage{height:220px}}
"""

EVIDENCE_FOCUS_JS = r"""
const productEvidenceFocus = (() => {
  const byId = id => document.getElementById(id);
  const root = byId("productEvidenceFocus");
  let view = null;
  let currentIndex = 0;
  let albumSignature = "";
  let optionSignature = "";
  let mediaGeneration = 0;
  let loadedProof = null;
  let proofTime = 0;
  let proofPending = false;
  const stages = {local_blocked:"等待资料", awaiting_preview:"待预览", preview_blocked:"预览未通过", ready_to_submit:"可提交", built:"平台已建品", submitted:"已送交，待核对", submission_failed:"提交失败"};
  const stageGates = {category_template:"类目模板",required_attributes:"必填属性",original_content:"原创内容",bootstrap_image:"锁定原图",pricing:"价格与包装"};

  function requestedSeed() { return new URLSearchParams(location.search).get("seed_id") || ""; }
  function title(item) { return item.supplier_title || item.supplier_product?.title || item.ozon_title || item.source_title || item.seed_id; }
  function safePhoto(value) {
    if (typeof value !== "string") return "";
    const url = value.trim();
    if (/^https?:\/\//i.test(url) || /^\/api\/batches\//.test(url)) return url;
    return "";
  }
  function thumbnail(url) {
    return url && url.startsWith("/api/batches/") && url.includes("/media-proof/") ? url + "?thumb=1" : url;
  }
  function setPhoto(image, url, alt, fallback="") {
    image.alt = alt;
    image.referrerPolicy = "no-referrer";
    if (image.dataset.url === url && image.dataset.fallback === fallback) return;
    image.dataset.url = url;
    image.dataset.fallback = fallback;
    image.hidden = !url;
    image.onerror = () => {
      if (fallback && image.getAttribute("src") !== fallback) { image.src = fallback; return; }
      image.hidden = true;
      if (image.id === "pfImage") { byId("pfEmpty").textContent = "此图暂时无法读取"; byId("pfEmpty").hidden = false; }
    };
    if (url) image.src = url;
    else image.removeAttribute("src");
  }

  function makeAlbum(item, sku, mode, proof) {
    const frames = [];
    const seen = new Set();
    function add(values, label, slot=1, fallback="") {
      for (const value of (Array.isArray(values) ? values : [values])) {
        const url = safePhoto(value);
        if (!url || seen.has(url)) continue;
        seen.add(url);
        frames.push({url,label,slot,fallback:safePhoto(fallback)});
      }
    }
    const master = item.subject_master || {};
    const confirmed = mode === "upload" ? !!item.bootstrap_image_ready
      : !!(sku && item.supplier_sku_selection && master.supplier_sku_id === sku.supplier_sku_id && master.selection_sha256 === item.supplier_sku_selection.selection_sha256 && master.selection_sha256);
    const originals = confirmed ? [item.bootstrap_image_url || master.source_image_url, ...(master.source_image_urls || [])] : [];
    if (proof?.source_url && confirmed) {
      add(proof.source_url,"确认主体原图",1,originals[0]);
      if (safePhoto(originals[0])) seen.add(safePhoto(originals[0]));
    }
    add(originals,"确认主体原图");
    add(sku?.image_urls, (mode === "review" && !item.supplier_sku_selection) ? "候选 SKU 专属图" : "锁定 SKU 专属图");
    add(proof?.anchor_url,"白底主体图");
    (proof?.frames || []).forEach(frame => { if (frame.url) add(frame.url,"商品成图 · " + (frame.label || frame.slot),frame.slot); });
    add(item.supplier_product?.images || item.supplier_source_images,"供应商公共图");
    add(item.ozon_images || item.ozon_reference_images,"Ozon 参考图");
    return frames;
  }

  function populateFacts() {
    const {item,mode,sku} = view;
    const brandField = (item.attribute_mapping || []).find(field => String(field.field_key) === "85" && field.status === "mapped");
    const attributes = item.supplier_attributes || item.supplier_product?.attributes || {};
    const rawBrand = attributes["品牌"] || attributes["brand"] || attributes["Brand"] || item.supplier_product?.brand;
    const rows = [
      ["供应商商品号", item.supplier_offer_id || item.supplier_sku_selection?.supplier_offer_id || item.supplier_product?.offer_id],
      ["规格",sku?.raw_label || sku?.combination_key],["SKU 编号",sku?.supplier_sku_id],
      ["供应商品牌",typeof rawBrand === "string" || typeof rawBrand === "number" ? rawBrand : null]
    ];
    if (mode === "upload") {
      rows.push(["上架品牌",brandField?.value],["提交阶段",stages[item.upload_stage] || item.upload_stage]);
      if (item.upload_submission?.status) rows.push(["提交记录",item.upload_submission.status]);
      if (item.upload_submission?.task_id != null) rows.push(["Ozon 任务号",String(item.upload_submission.task_id)]);
      if (item.blocking_gates?.length) rows.push(["待完成",item.blocking_gates.map(key => stageGates[key] || key).join("、")]);
    } else {
      rows.push(["款式确认",item.supplier_sku_selection ? "已锁定" : (sku ? "候选待确认" : "待选择")]);
    }
    const facts = byId("pfFacts");
    facts.replaceChildren();
    for (const [label,value] of rows) {
      const row = document.createElement("div"), key = document.createElement("dt"), entry = document.createElement("dd");
      key.textContent = label;
      entry.textContent = value == null || value === "" ? "暂无记录" : String(value);
      row.append(key,entry); facts.append(row);
    }
  }

  function mediaHref(slot) { return "/batches/" + encodeURIComponent(view.runId) + "/media?seed_id=" + encodeURIComponent(view.item.seed_id) + "&slot=" + encodeURIComponent(slot); }
  function drawFrame(index) {
    const frames = view.frames;
    currentIndex = Math.max(0,Math.min(index,frames.length-1));
    const frame = frames[currentIndex];
    const image = byId("pfImage"), empty = byId("pfEmpty");
    if (image.dataset.url !== (frame?.url || "") || !frame) {
      empty.hidden = !!frame; empty.textContent = "当前商品尚无图片证据";
    }
    setPhoto(image,frame?.url || "",frame?.label || "",frame?.fallback || "");
    byId("pfFrameName").textContent = frame?.label || "图片证据";
    byId("pfFrameCount").textContent = frames.length ? (currentIndex + 1) + " / " + frames.length : "0 / 0";
    byId("pfMedia").href = mediaHref(frame?.slot || 1);
    [["pfPrev",-1],["pfNext",1]].forEach(([id,delta]) => {
      const button = byId(id), neighbor = frames[(currentIndex + delta + frames.length) % frames.length];
      button.style.visibility = frames.length < 2 ? "hidden" : "";
      button.disabled = frames.length < 2;
      setPhoto(button.querySelector("img"),thumbnail(neighbor?.url) || "","",neighbor?.fallback);
    });
    Array.from(byId("pfStrip").children).forEach((button,n) => button.setAttribute("aria-pressed",String(n === currentIndex)));
  }

  function refreshAlbum() {
    const previous = view.frames[currentIndex]?.url;
    view.frames = makeAlbum(view.item,view.sku,view.mode,loadedProof);
    const signature = JSON.stringify([view.key,view.frames]);
    if (signature === albumSignature) return;
    albumSignature = signature;
    const strip = byId("pfStrip"); strip.replaceChildren();
    view.frames.forEach((frame,index) => {
      const button = document.createElement("button"), img = document.createElement("img");
      button.type = "button"; button.title = frame.label + " " + (index + 1);
      button.setAttribute("aria-label",button.title); img.loading = "lazy";
      setPhoto(img,thumbnail(frame.url),"",frame.fallback); button.append(img);
      button.addEventListener("click",() => drawFrame(index)); strip.append(button);
    });
    const retained = view.frames.findIndex(frame => frame.url === previous || (!!previous && frame.fallback === previous));
    drawFrame(retained < 0 ? 0 : retained);
  }

  async function loadMediaProof() {
    if (!view?.binding || proofPending || Date.now() - proofTime < 60000) return;
    proofPending = true;
    proofTime = Date.now();
    const generation = mediaGeneration;
    try {
      const response = await fetch("/api/batches/" + encodeURIComponent(view.runId) + "/media-proof?seed_id=" + encodeURIComponent(view.item.seed_id));
      if (!response.ok || generation !== mediaGeneration) return;
      const result = await response.json();
      if (generation !== mediaGeneration) return;
      const proof = (result.data?.products || []).find(product => product.seed_id === view.item.seed_id);
      if (proof && proof.supplier_sku_id === view.sku?.supplier_sku_id && proof.selection_sha256 === view.binding) {
        loadedProof = proof; refreshAlbum();
      }
    } catch { /* Existing SKU evidence remains available while media is unavailable. */ }
    finally { if (generation === mediaGeneration) proofPending = false; }
  }

  function show(item, items, sku, mode, runId, onSelect, onDecision) {
    if (!item || !root) {
      if (root) root.hidden = true;
      view = null; mediaGeneration++; proofPending = false; loadedProof = null; return;
    }
    root.hidden = false;
    const binding = item.supplier_selection_sha256 || item.supplier_sku_selection?.selection_sha256 || "";
    const master = item.subject_master || {};
    const key = JSON.stringify([mode,runId,item.seed_id,sku?.supplier_sku_id,binding,master.subject_master_sha256 || master.source_sha256 || master.source_image_url]);
    const changed = view?.key !== key;
    const productChanged = view?.runId !== runId || view?.item.seed_id !== item.seed_id;
    if (changed) { currentIndex = 0; mediaGeneration++; proofPending = false; proofTime = 0; loadedProof = null; }
    const previousFrames = !changed && view ? view.frames : [];
    view = {item,sku,mode,runId,key,binding,onSelect,onDecision,frames:previousFrames};
    const url = new URL(location.href);
    if (url.searchParams.get("seed_id") !== String(item.seed_id)) { url.searchParams.set("seed_id",item.seed_id); history.replaceState(history.state,"",url); }
    if (productChanged) window.dispatchEvent(new CustomEvent("wb:selection", {detail:{runId,seedId:item.seed_id}}));
    const seed = encodeURIComponent(item.seed_id), base = "/batches/" + encodeURIComponent(runId);
    byId("pfBatch").href = "/?run_id=" + encodeURIComponent(runId) + "&seed_id=" + seed;
    [["batchOverviewNav",byId("pfBatch").href],["supplierReviewNav",base+"/supplier-review?seed_id="+seed],["imageProcessingNav",base+"/images?seed_id="+seed],["uploadDraftNav",base+"/upload?seed_id="+seed]].forEach(([id,href]) => { if (byId(id)) byId(id).href = href; });
    byId("pfMode").textContent = mode === "upload" ? "上品预检" : "供应商审核";
    byId("pfHeading").textContent = title(item);
    byId("pfProofHeading").textContent = mode === "upload" ? "本件提交资料" : "供货依据";
    byId("pfDecision").textContent = mode === "upload" ? "查看本件发布校验" : "核对规格与主体";
    const select = byId("pfProduct"), opts = JSON.stringify(items.map(entry => [entry.seed_id,title(entry)]));
    if (opts !== optionSignature) {
      optionSignature = opts; select.replaceChildren();
      items.forEach((entry,index) => { const option = document.createElement("option"); option.value = entry.seed_id; option.textContent = (index+1) + " · " + title(entry); select.append(option); });
    }
    select.value = item.seed_id;
    populateFacts(); refreshAlbum(); loadMediaProof();
  }
  function move(delta) { if (view?.frames.length > 1) drawFrame((currentIndex + delta + view.frames.length) % view.frames.length); }
  if (root) {
    byId("pfPrev").addEventListener("click",() => move(-1)); byId("pfNext").addEventListener("click",() => move(1));
    byId("pfProduct").addEventListener("change",event => view?.onSelect(event.target.value));
    byId("pfDecision").addEventListener("click",() => view?.onDecision());
    byId("pfStage").addEventListener("keydown",event => { if (event.key === "ArrowLeft" || event.key === "ArrowRight") { event.preventDefault(); move(event.key === "ArrowLeft" ? -1 : 1); } });
  }
  return {show,requestedSeed};
})();
"""
