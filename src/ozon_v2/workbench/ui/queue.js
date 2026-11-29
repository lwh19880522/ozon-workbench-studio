(() => {
  "use strict";
  const root = document.querySelector("#wb-desk");
  if (!root) return;
  const node = name => document.getElementById("wb-" + name);
  const labels = {collecting:"采集中", review:"待核 SKU", draft:"上品草稿", ready:"可提交", processing:"提交处理中", submitted:"已建品", blocked:"待处理"};
  const runLabels = {created:"新建",ozon_collecting:"采集中",supplier_collecting:"货源采集",supplier_review:"货源审核",waiting_supplier_review:"货源审核",upload_pending:"准备建品",upload_preparing:"上品准备",image_tasks_ready:"媒体处理",done:"已完成"};
  let currentRun = "", currentSeed = "", products = [], images = [], selectedFrame = 0;
  let lastQueue = 0, lastHistory = 0, serial = 0, pendingRun = null, queueVersion = "", mediaVersion = 0, loadedMediaKey = "";
  let batchRecords = [], lastMediaRead = 0;
  const initialSeed = new URLSearchParams(location.search).get("seed_id") || "";
  const label = item => item.stage || labels[item.status] || item.status || "状态待读取";
  const count = n => String(n).padStart(2, "0");
  const url = (run, path, seed) => "/batches/" + encodeURIComponent(run) + "/" + path + (seed ? "?seed_id=" + encodeURIComponent(seed) : "");
  function el(tag, cls, text) {
    const result = document.createElement(tag);
    if (cls) result.className = cls;
    if (text !== undefined) result.textContent = text;
    return result;
  }
  function message(target, text) { target.replaceChildren(el("p", "wb-empty", text)); }
  function imageUrl(value) {
    if (!value) return "";
    try { const candidate = new URL(value, location.href); return /^https?:$/.test(candidate.protocol) ? candidate.href : ""; }
    catch (_) { return ""; }
  }
  function picture(src, className, alt) {
    const img = el("img", className);
    img.alt = alt || ""; img.decoding = "async"; img.referrerPolicy = "no-referrer";
    img.addEventListener("error", () => { img.hidden = true; });
    img.src = src; return img;
  }
  function thumbnail(src) {
    const url = new URL(src, location.href);
    if (url.origin === location.origin && url.pathname.includes("/media-proof/")) url.searchParams.set("thumb", "1");
    return url.href;
  }
  async function request(path) {
    const response = await fetch(path, {cache:"no-store"});
    if (!response.ok) throw new Error("HTTP " + response.status);
    const result = await response.json();
    if (!result.ok) throw new Error(result.message || "数据读取失败");
    return result.data;
  }
  function syncContext() {
    const here = new URL(location.href);
    if (currentRun) here.searchParams.set("run_id", currentRun); else here.searchParams.delete("run_id");
    if (currentSeed) here.searchParams.set("seed_id", currentSeed); else here.searchParams.delete("seed_id");
    if (here.href !== location.href) history.replaceState(null, "", here);
    window.dispatchEvent(new CustomEvent("wb:selection",{detail:{runId:currentRun,seedId:currentSeed}}));
  }
  function drawHistory() {
    const list = node("batches");
    const fragment = document.createDocumentFragment();
    batchRecords.forEach(batch => {
      const a = el("a","wb-batch"); a.href = "/?run_id=" + encodeURIComponent(batch.run_id);
      if (batch.run_id === currentRun) a.setAttribute("aria-current","true");
      const copy = el("span");
      const date = String(batch.created_at || "").slice(0,10);
      copy.append(el("strong","", date ? date + " 批次" : "运营批次"),el("small","wb-code",batch.run_id));
      const qty = el("span","wb-batch-qty",String(batch.target_count ?? "—"));
      qty.title = "批次目标商品数"; a.title = runLabels[batch.status] || batch.status || ""; a.append(copy,qty); fragment.append(a);
    });
    if (batchRecords.length) list.replaceChildren(fragment);
    else message(list,"还没有批次。可在下方「批次控制」开始采集。");
    node("run-count").textContent = count(batchRecords.length);
  }
  let historyLoading = false;
  async function loadHistory() {
    if (historyLoading || Date.now()-lastHistory < 45000) return;
    historyLoading = true;
    try {
      batchRecords = (await request("/api/operations/batches")).items || [];
      lastHistory = Date.now(); drawHistory();
    } catch (_) { if (!batchRecords.length) message(node("batches"),"批次历史暂时无法读取。"); }
    finally { historyLoading = false; }
  }
  function visibleItems() {
    const term = node("search").value.trim().toLocaleLowerCase();
    const state = node("filter").value;
    return products.filter(item => (!state || item.status === state) && (!term ||
      [item.title,item.spec,item.sku_id,item.offer_id,item.seller_offer_id,item.seed_id].some(v=>String(v || "").toLocaleLowerCase().includes(term))));
  }
  function pill(item) { const badge = el("span","wb-state",label(item)); badge.dataset.status = item.status || ""; return badge; }
  function drawList(rows) {
    const list = node("items");
    node("result-count").textContent = rows.length + " 件";
    const active = document.activeElement?.closest(".wb-row")?.dataset.seed;
    const fragment = document.createDocumentFragment();
    rows.forEach(item => {
      const button = el("button","wb-row"); button.type = "button"; button.dataset.seed = item.seed_id;
      button.setAttribute("aria-pressed",String(item.seed_id === currentSeed));
      const thumb = el("span","wb-thumb"); const src=imageUrl(item.image_url);
      if (src) { const img=picture(thumbnail(src),"",""); img.loading="lazy"; thumb.append(img); }
      const copy = el("span","wb-row-copy"); const name=el("strong","",item.title || item.seed_id); name.title=name.textContent;
      copy.append(name,el("small","",item.spec || item.offer_id || item.seed_id),pill(item));
      button.append(thumb,copy,el("span","wb-arrow","›")); fragment.append(button);
    });
    if (rows.length) list.replaceChildren(fragment);
    else message(list,products.length?"当前筛选没有匹配商品。":"此批次尚无商品，采集进展见下方运行控制。");
    drawRailItems();
    if (active) Array.from(list.querySelectorAll(".wb-row")).find(b=>b.dataset.seed===active)?.focus({preventScroll:true});
  }
  const railSlot = document.getElementById("wb-rail-items");
  const railFallback = railSlot ? [...railSlot.children] : [];
  function drawRailItems() {
    if (!railSlot) return;
    if (!products.length) {
      if (railFallback.length) railSlot.replaceChildren(...railFallback);
      return;
    }
    const fragment = document.createDocumentFragment();
    products.slice(0, 6).forEach((item, index) => {
      const btn = el("button", "wb-rail-thumb");
      btn.type = "button";
      btn.dataset.seed = item.seed_id;
      btn.title = item.title || item.seed_id;
      btn.setAttribute("aria-label", "切换商品：" + (item.title || item.seed_id));
      btn.setAttribute("aria-pressed", String(item.seed_id === currentSeed));
      const src = imageUrl(item.image_url);
      if (src) {
        const img = picture(thumbnail(src), "", "");
        img.loading = "lazy";
        btn.append(img);
      } else {
        btn.textContent = count(index + 1);
      }
      fragment.append(btn);
    });
    railSlot.replaceChildren(fragment);
  }
  if (railSlot) {
    railSlot.addEventListener("click", event => {
      const btn = event.target.closest("button.wb-rail-thumb");
      if (btn && btn.dataset.seed) select(btn.dataset.seed, false, true);
    });
  }
  function selectFilm(index) {
    if (!images[index]) return;
    selectedFrame=index;
    const belt=node("detail").querySelector(".wb-belt");
    if (!belt) return;
    belt.querySelectorAll("button").forEach((button,i)=>button.setAttribute("aria-pressed",String(i===index)));
    belt.nextElementSibling.textContent = count(index+1)+" / "+count(images.length)+"　"+images[index].label;
  }
  function renderMedia(item) {
    const slot = node("detail").querySelector(".wb-photos");
    if (!slot) return;
    if (!images.length) { message(slot,"尚无可展示的商品图片"); return; }
    const belt=el("div","wb-belt");belt.setAttribute("aria-label","商品图片，点选聚焦");
    images.forEach((photo,index)=>{
      const btn=el("button","wb-tile");btn.type="button";btn.dataset.index=String(index);
      btn.setAttribute("aria-label","查看"+photo.label);btn.append(picture(photo.url,"",photo.label),el("span","wb-frame-id",count(index+1)));belt.append(btn);
    });
    slot.replaceChildren(belt,el("div","wb-frame-caption")); selectFilm(Math.min(selectedFrame,images.length-1));
  }
  function fetchMedia(item) {
    const key = currentRun + "/" + item.seed_id;
    if (key === loadedMediaKey && Date.now()-lastMediaRead < 60000) return;
    loadedMediaKey=key;lastMediaRead=Date.now();const stamp=++mediaVersion;
    request("/api/batches/"+encodeURIComponent(currentRun)+"/media-proof?seed_id="+encodeURIComponent(item.seed_id)).then(data=>{
      if(stamp!==mediaVersion || item.seed_id!==currentSeed) return;
      const proof=(data.products||[]).find(entry=>entry.seed_id===item.seed_id);
      if(!proof)return;
      const local=imageUrl(proof.source_url), existing=imageUrl(item.image_url);
      const frames=(proof.frames||[]).filter(f=>imageUrl(f.url)).slice(0,2);
      const next=[];
      if(local)next.push({url:local,label:"锁定供应商原图"});
      if(existing && !local)next.push({url:existing,label:item.image_label||"采集图片"});
      frames.forEach(f=>next.push({url:imageUrl(f.url),label:f.label || "成图 "+f.slot}));
      if(JSON.stringify(next)!==JSON.stringify(images)){images=next;renderMedia(item);}
    }).catch(()=>{ if(stamp===mediaVersion)loadedMediaKey=""; });
  }
  function drawDetail(item) {
    const target=node("detail"); target.replaceChildren();
    node("seed-tag").textContent=item?.seed_id || "";
    if(!item){message(target,products.length?"选择匹配的商品查看档案。":"抽取种子或选择其他批次后可查看商品。");return;}
    const head=el("div","wb-item-head"), heading=el("div");
    heading.append(el("p","wb-kicker",item.category||"批次商品"), el("h3","wb-name",item.title||item.seed_id));
    head.append(heading,pill(item)); target.append(head, el("div","wb-photos"));
    renderMedia(item);
    const facts=el("dl","wb-facts");
    [["锁定规格",item.spec || item.sku_id || "尚未锁定"],["1688 商品号",item.offer_id || "尚未关联"]].forEach(([key,value])=>{
      const row=el("div");row.append(el("dt","",key),el("dd","",value));facts.append(row);
    });
    target.append(facts);
    const actions=el("div","wb-item-actions");
    const next = ["ready","submitted","processing","draft","blocked"].includes(item.status) ? "upload" : "supplier-review";
    const cta=el("a","wb-cta", next==="upload" ? (item.status==="submitted"?"查看上品记录":"打开上品预检") : "核对商品与 SKU");
    cta.href=url(currentRun,next,item.seed_id);
    const media=el("a","wb-secondary","原图对照 ↗");media.href=url(currentRun,"media",item.seed_id);
    const imagesLink=el("a","wb-secondary","图片处理 ↗");imagesLink.href=url(currentRun,"images",item.seed_id);
    actions.append(cta,media,imagesLink);target.append(actions);
    if(item.detail)target.append(el("p","wb-item-note",item.detail));
    fetchMedia(item);
  }
  function select(seed, force=false, reveal=false) {
    const item=products.find(p=>p.seed_id===seed);
    const changed=currentSeed!==seed;
    currentSeed=item?.seed_id||"";
    if(changed||force){
      if(changed||!loadedMediaKey){++mediaVersion;loadedMediaKey="";selectedFrame=0;const src=imageUrl(item?.image_url);images=src?[{url:src,label:item.image_label||"采集图片"}]:[];}
      drawDetail(item);syncContext();
    }
    const list=node("items");
    list.querySelectorAll("button").forEach(b=>{
      const selected=b.dataset.seed===currentSeed;
      b.setAttribute("aria-pressed",String(selected));
      if(selected && (changed || reveal)) {
        const box=list.getBoundingClientRect(), row=b.getBoundingClientRect();
        if(row.left<box.left) list.scrollLeft+=row.left-box.left;
        else if(row.right>box.right) list.scrollLeft+=row.right-box.right;
        if(row.top<box.top) list.scrollTop+=row.top-box.top;
        else if(row.bottom>box.bottom) list.scrollTop+=row.bottom-box.bottom;
      }
    });
    if (railSlot) {
      railSlot.querySelectorAll("button.wb-rail-thumb").forEach(b => {
        b.setAttribute("aria-pressed", String(b.dataset.seed === currentSeed));
      });
    }
  }
  function filterRows(force=false) {
    const rows=visibleItems();drawList(rows);
    const seed=rows.some(i=>i.seed_id===currentSeed)?currentSeed:rows.some(i=>i.seed_id===initialSeed)?initialSeed:rows[0]?.seed_id||"";
    select(seed,force,!force);
  }
  function stats() {
    node("total").textContent=count(products.length);
    node("review-count").textContent=count(products.filter(p=>["review","blocked"].includes(p.status)).length);
    node("sent-count").textContent=count(products.filter(p=>p.status==="submitted").length);
    const locked=products.filter(p=>p.sku_id).length;
    node("locked").textContent=count(locked);node("lock-total").textContent=count(products.length);
    node("lock-progress").max=Math.max(products.length,1);node("lock-progress").value=locked;
    const select=node("filter"), old=select.value;
    select.replaceChildren(new Option("全部状态",""));
    Object.entries(labels).filter(([key])=>products.some(p=>p.status===key)).forEach(([key,label])=>select.add(new Option(label,key)));
    if([...select.options].some(o=>o.value===old))select.value=old;
  }
  async function syncRun(runId, revision="") {
    loadHistory();
    const changed=runId!==currentRun;
    if(changed){
      if(currentRun){node("search").value="";node("filter").value="";}
      currentRun=runId;currentSeed="";products=[];images=[];selectedFrame=0;loadedMediaKey="";pendingRun=null;++mediaVersion;++serial;
      lastQueue=0;queueVersion="";node("result-count").textContent="";drawHistory();stats();drawDetail(null);syncContext();
      message(node("items"),runId?"正在读取此批次商品…":"创建批次后显示商品。");
    }
    if(!runId){
      if(!node("result-count").textContent){stats();drawList([]);drawDetail(null);document.getElementById("runConsole").open=true;}
      syncContext();return;
    }
    if(pendingRun===runId || (!changed&&revision===queueVersion&&Date.now()-lastQueue<15000))return;
    pendingRun=runId;const stamp=++serial;
    try{
      const result=await request("/api/batches/"+encodeURIComponent(runId)+"/queue");
      if(serial!==stamp)return;
      const next=result.items||[], differs=JSON.stringify(next)!==JSON.stringify(products);
      lastQueue=Date.now();queueVersion=revision;
      if(differs||changed||!node("result-count").textContent){
        if (JSON.stringify(products.find(p=>p.seed_id===currentSeed)) !== JSON.stringify(next.find(p=>p.seed_id===currentSeed))) loadedMediaKey="";
        products=next;stats();filterRows(true);
      } else if(currentSeed){const item=products.find(p=>p.seed_id===currentSeed);if(item)fetchMedia(item);}
    }catch(_){if(serial===stamp&&!products.length){message(node("items"),"商品队列读取失败，稍后自动重试。");}}
    finally{if(serial===stamp)pendingRun=null;}
  }
  node("search").addEventListener("input",()=>filterRows());
  node("filter").addEventListener("change",()=>filterRows());
  window.matchMedia("(max-width:680px)").addEventListener("change",()=>select(currentSeed,false,true));
  node("items").addEventListener("click",event=>{const row=event.target.closest(".wb-row");if(row)select(row.dataset.seed);});
  node("items").addEventListener("keydown",event=>{
    if(!["ArrowDown","ArrowUp"].includes(event.key))return;
    const rows=[...node("items").querySelectorAll(".wb-row")], index=rows.indexOf(event.target.closest(".wb-row"));
    if(index<0)return;event.preventDefault();const next=rows[(index+(event.key==="ArrowDown"?1:-1)+rows.length)%rows.length];
    next.focus();select(next.dataset.seed);
  });
  node("detail").addEventListener("click",event=>{const b=event.target.closest(".wb-tile");if(b)selectFilm(Number(b.dataset.index));});
  document.addEventListener("keydown",event=>{if((event.ctrlKey||event.metaKey)&&event.key.toLowerCase()==="k"){event.preventDefault();node("search").focus();node("search").select();}});
  window.addEventListener("wb:run",event=>syncRun(event.detail.id,event.detail.revision));
  if(location.hash==="#batchControls")document.getElementById("runConsole").open=true;
  loadHistory();
})();
