(() => {
  "use strict";
  const root = document.querySelector(".cmp-workspace");
  const el = id => document.getElementById("cmp-" + id);
  const stage = root.querySelector(".cmp-stage");
  const plate = root.querySelector(".cmp-plate");
  const reduced = window.matchMedia("(prefers-reduced-motion: reduce)");
  const range = el("range");
  const scan = el("scan");
  const selector = el("product");
  const fill = (id, text) => { el(id).textContent = text; };
  const image = (node, url, alt = "") => {
    node.alt = alt;
    node.hidden = !url;
    if (url && node.getAttribute("src") !== url) node.src = url;
    if (!url) node.removeAttribute("src");
  };
  const thumb = url => url && url + "?thumb=1";
  const pad = n => String(n).padStart(2, "0");
  const statuses = {completed:"已完成",pending:"待处理",in_progress:"处理中",grid_ready:"已生成网格",awaiting_product:"等待建品",failed:"处理失败",manual_review_required:"等待人工复核",approved:"已批准",stopped:"已停止"};
  const frameStates = {accepted:"逐图记录已接受",approved:"逐图记录已批准",repair_requested:"逐图记录待修",manual_review_required:"逐图记录待复核"};
  let products = [], product = null, index = 0;
  let wantedMode = "compare", cut = 50, animation = null, pointerId = null;

  function setCut(value) {
    cut = Math.max(0, Math.min(100, Math.round(value)));
    plate.style.setProperty("--cut", cut + "%");
    range.value = cut;
    range.setAttribute("aria-valuetext", "原图显示 " + cut + "%");
  }

  function stopScan() {
    if (animation !== null) cancelAnimationFrame(animation);
    animation = null;
    scan.setAttribute("aria-pressed", "false");
    scan.textContent = reduced.matches ? "逐步对照" : "自动扫描对照";
  }

  function refreshMode() {
    const frame = product.frames[index];
    const hasPair = Boolean(product.source_url && frame.url);
    const compare = hasPair && wantedMode === "compare";
    el("focus").setAttribute("aria-pressed", String(!compare));
    el("compare").setAttribute("aria-pressed", String(compare));
    el("compare").disabled = !hasPair;
    el("source-layer").hidden = !compare;
    el("divider").hidden = !compare;
    range.hidden = !compare;
    scan.disabled = !hasPair;
    image(el("source"), compare ? product.source_url : null, "锁定供应商规格原图");
    const display = frame.url || product.source_url;
    image(el("art"), display, frame.url ? frame.label : "锁定供应商规格原图");
    el("missing").hidden = Boolean(display);
    fill("missing", "暂无可展示的规格原图或成图");
    fill("left", compare ? "锁定原图" : "");
    fill("right", frame.url ? "本地成图" : product.source_url ? "仅显示锁定原图" : "");
    if (!compare) stopScan();
  }

  function setLinks() {
    const path = "/batches/" + encodeURIComponent(root.dataset.run);
    const query = "?seed_id=" + encodeURIComponent(product.seed_id);
    el("back").href = path + "/supplier-review" + query;
    if (el("images")) el("images").href = path + "/images" + query;
    el("upload").href = path + "/upload" + query;
  }

  function updateLocation() {
    const url = new URL(location.href);
    url.searchParams.set("seed_id", product.seed_id);
    url.searchParams.set("slot", product.frames[index].slot);
    history.replaceState(null, "", url);
  }

  function renderFrame(moveFilm = true) {
    stopScan();
    const frame = product.frames[index];
    const available = product.frames.filter(row => row.url).length;
    fill("frame", pad(frame.slot) + " / " + pad(product.frames.length) + "　" + frame.label);
    fill("detail", frame.label);
    fill("file-state", frameStates[frame.recorded_status] || (frame.url ? "已登记本地成图" : "该图位暂无可用成图"));
    fill("origin", product.source_url ? "本机锁定原图" : "尚未取得锁定原图");
    fill("count", available + " / " + product.frames.length + " 张");
    fill("task", statuses[product.package_status || product.job_status] || product.package_status || product.job_status || "暂无任务记录");
    fill("receipt", product.gallery_confirmed ? "整组已确认" : "尚无确认记录");
    for (const [id, direction] of [["prev",-1], ["next",1]]) {
      const node = el(id);
      const peer = product.frames[(index + direction + product.frames.length) % product.frames.length];
      image(node.querySelector("img"), thumb(peer.url));
      node.setAttribute("aria-label", (direction < 0 ? "上一张 " : "下一张 ") + pad(peer.slot) + " " + peer.label);
    }
    for (const [i, button] of [...el("film").children].entries()) button.setAttribute("aria-pressed", String(index === i));
    const tile = el("film").children[index];
    const rail = el("film");
    if (moveFilm && tile) {
      const t = tile.getBoundingClientRect(), r = rail.getBoundingClientRect();
      if (t.left < r.left) rail.scrollLeft -= r.left - t.left;
      else if (t.right > r.right) rail.scrollLeft += t.right - r.right;
    }
    refreshMode();
    updateLocation();
  }

  function makeFilm() {
    const buttons = product.frames.map((frame, i) => {
      const button = document.createElement("button");
      button.type = "button";
      button.setAttribute("aria-label", pad(frame.slot) + " " + frame.label + (frame.url ? "" : "，缺图"));
      if (frame.url) {
        const img = document.createElement("img");
        image(img, thumb(frame.url));
        img.addEventListener("error", () => { img.hidden = true; });
        button.append(img);
      } else {
        const note = document.createElement("small");
        note.textContent = "缺图";
        button.append(note);
      }
      const number = document.createElement("span");
      number.textContent = pad(frame.slot);
      button.append(number);
      button.addEventListener("click", () => { index = i; renderFrame(); });
      return button;
    });
    el("film").replaceChildren(...buttons);
  }

  function showProduct(id, slot) {
    stopScan();
    product = products.find(item => item.seed_id === id) || null;
    el("layout").hidden = !product;
    el("notice").hidden = Boolean(product);
    selector.value = product ? product.seed_id : "";
    if (!product) {
      fill("title", "媒体校样");
      fill("subtitle", "");
      fill("notice", products.length ? "当前商品不在此批次。可在上方选择商品。" : "此批次尚无商品校样。");
      return;
    }
    index = product.frames.findIndex(frame => frame.slot === slot);
    if (index < 0) index = Math.max(0, product.frames.findIndex(frame => frame.url));
    fill("title", product.name);
    el("title").title = product.name;
    fill("subtitle", product.spec || product.seed_id);
    fill("spec", product.spec || "规格尚未锁定");
    setCut(50);
    setLinks();
    makeFilm();
    renderFrame(false);
    window.dispatchEvent(new CustomEvent("wb:selection", {detail:{runId:root.dataset.run, seedId:product.seed_id}}));
  }

  function fromLocation() {
    const query = new URL(location.href).searchParams;
    showProduct(query.get("seed_id") || products.find(item => item.frames.some(frame => frame.url))?.seed_id || products[0]?.seed_id, Number(query.get("slot")));
  }

  function step(direction) {
    if (!product) return;
    index = (index + direction + product.frames.length) % product.frames.length;
    renderFrame();
  }

  for (const [id, mode] of [["focus","focus"], ["compare","compare"]]) {
    el(id).addEventListener("click", () => { wantedMode = mode; refreshMode(); });
  }
  el("prev").addEventListener("click", () => step(-1));
  el("next").addEventListener("click", () => step(1));
  selector.addEventListener("change", () => showProduct(selector.value, 0));
  range.addEventListener("input", () => { stopScan(); setCut(Number(range.value)); });

  function pointerCut(event) {
    const rect = plate.getBoundingClientRect();
    setCut(100 * (event.clientX - rect.left) / rect.width);
  }
  range.addEventListener("pointerdown", event => {
    if (event.button !== 0 || !event.isPrimary) return;
    event.preventDefault();
    stopScan();
    pointerId = event.pointerId;
    range.focus({preventScroll:true});
    range.setPointerCapture(pointerId);
    pointerCut(event);
  });
  range.addEventListener("pointermove", event => { if (pointerId === event.pointerId) pointerCut(event); });
  range.addEventListener("pointerup", event => {
    if (pointerId === event.pointerId) { pointerCut(event); pointerId = null; }
  });
  range.addEventListener("pointercancel", () => { pointerId = null; });
  range.addEventListener("lostpointercapture", () => { pointerId = null; });
  root.addEventListener("keydown", event => {
    if (event.defaultPrevented || event.altKey || event.ctrlKey || event.metaKey || !product) return;
    if (event.key === "Escape" && animation !== null) { stopScan(); return; }
    if (!(stage.contains(event.target) || el("film").contains(event.target))) return;
    if (event.target === range && ["ArrowLeft","ArrowRight","Home","End"].includes(event.key)) {
      stopScan(); // The native range handles fine adjustments and endpoints.
      return;
    }
    if (["ArrowLeft","ArrowRight","ArrowUp","ArrowDown"].includes(event.key)) {
      event.preventDefault();
      step(["ArrowLeft","ArrowUp"].includes(event.key) ? -1 : 1);
      if (el("film").contains(event.target)) el("film").children[index].focus({preventScroll:true});
    }
  });
  scan.addEventListener("click", () => {
    if (animation !== null) { stopScan(); return; }
    wantedMode = "compare";
    refreshMode();
    if (reduced.matches) { setCut(cut >= 100 ? 0 : (Math.floor(cut / 25) + 1) * 25); return; }
    const start = performance.now(), offset = cut;
    scan.textContent = "停止扫描";
    scan.setAttribute("aria-pressed", "true");
    const tick = now => {
      const progress = (offset + (now - start) / 32) % 200;
      setCut(progress > 100 ? 200 - progress : progress);
      animation = requestAnimationFrame(tick);
    };
    animation = requestAnimationFrame(tick);
  });
  reduced.addEventListener("change", stopScan);
  document.addEventListener("visibilitychange", () => { if (document.hidden) stopScan(); });
  window.addEventListener("pagehide", stopScan);
  window.addEventListener("popstate", fromLocation);
  for (const id of ["art","source"]) el(id).addEventListener("error", event => {
    if (!product) return;
    const url = event.target.getAttribute("src");
    if (!url) return;
    if (url === product.source_url) product.source_url = null;
    else if (url === product.frames[index].url) product.frames[index].url = null;
    else return;
    makeFilm();
    renderFrame(false);
  });
  for (const id of ["prev","next"]) el(id).querySelector("img").addEventListener("error", event => { event.target.hidden = true; });

  async function load() {
    try {
      const response = await fetch("/api/batches/" + encodeURIComponent(root.dataset.run) + "/media-proof");
      if (!response.ok) throw Error("无法读取批次媒体记录");
      const payload = await response.json();
      products = payload.data.products;
      const options = products.map(item => {
        const option = document.createElement("option");
        option.value = item.seed_id;
        option.textContent = item.name + (item.spec ? " · " + item.spec : "");
        return option;
      });
      selector.replaceChildren(...options);
      selector.disabled = !products.length;
      fromLocation();
    } catch (_) {
      fill("title", "媒体校样");
      fill("notice", "批次媒体记录暂时无法读取。刷新页面可重试。");
      el("notice").hidden = false;
    }
  }
  stopScan();
  load();
})();
