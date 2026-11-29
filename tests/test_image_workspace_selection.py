from __future__ import annotations

import json
import re
import shutil
import subprocess
import unittest

from ozon_v2.workbench.local_server import build_image_workspace_html
from ozon_v2.workbench.workspace_ui import ui_resource


def _extract_inline_script(page_html: str) -> str:
    scripts = re.findall(r"<script[^>]*>(.*?)</script>", page_html, flags=re.S)
    assert len(scripts) == 1, f"Expected 1 inline script in image workspace HTML, found {len(scripts)}"
    return scripts[0]


class ImageWorkspaceSelectionTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "Node is required for browser view behavior tests")
    def test_image_workspace_seed_selection_navigation_polling_and_empty_safety(self) -> None:
        run_id = "run-img-01"
        raw_html = build_image_workspace_html(run_id)
        image_script = _extract_inline_script(raw_html)
        nav_script = ui_resource("navigation.js")

        # Verify original critical IDs and controller command remain intact.
        for token in (
            'id="imageItems"',
            'id="previousImageItem"',
            'id="nextImageItem"',
            'id="imageItemPosition"',
            'id="imageControllerCommand"',
            'id="copyImageControllerCommand"',
            'id="approveImageJob"',
            'id="submitImageRepairs"',
            'id="stopImageJob"',
            'id="resumeImageJob"',
        ):
            self.assertIn(token, raw_html)

        harness = r"""
"use strict";
const assert = require("node:assert/strict");
const vm = require("node:vm");

const IMAGE_SCRIPT = __IMAGE_SCRIPT__;
const NAV_SCRIPT = __NAV_SCRIPT__;

class ClassList {
  constructor() { this.set = new Set(); }
  add(...items) { items.forEach((item) => this.set.add(item)); }
  remove(...items) { items.forEach((item) => this.set.delete(item)); }
  toggle(item, force) {
    const next = force === undefined ? !this.set.has(item) : Boolean(force);
    if (next) this.set.add(item); else this.set.delete(item);
    return next;
  }
  contains(item) { return this.set.has(item); }
}

class FakeElement {
  constructor(tag = "div", id = "") {
    this.tagName = String(tag).toUpperCase();
    this.id = id;
    this.children = [];
    this.dataset = {};
    this.attributes = new Map();
    this.events = new Map();
    this.style = {};
    this.classList = new ClassList();
    this.className = "";
    this.textContent = "";
    this.innerHTML = "";
    this.href = "";
    this.value = "";
    this.checked = false;
    this.disabled = false;
    this.hidden = false;
    this.scrollTop = 0;
  }
  addEventListener(type, fn) {
    const list = this.events.get(type) || [];
    list.push(fn);
    this.events.set(type, list);
  }
  emit(type, event = {}) {
    if (type === "click" && this.disabled) return;
    const list = this.events.get(type) || [];
    for (const fn of list) fn({ target: this, preventDefault() {}, ...event });
  }
  click() { this.emit("click"); }
  append(...nodes) { this.children.push(...nodes); }
  replaceChildren(...nodes) { this.children = [...nodes]; }
  setAttribute(key, value) { this.attributes.set(key, String(value)); }
  getAttribute(key) { return this.attributes.get(key); }
  removeAttribute(key) { this.attributes.delete(key); if (key === "href") this.href = ""; }
  contains(target) { return this === target || this.children.some((c) => c && typeof c.contains === "function" && c.contains(target)); }
  querySelector(selector) {
    return this.querySelectorAll(selector)[0] || null;
  }
  querySelectorAll(selector) {
    const matches = [];
    const matchNode = (node) => {
      if (!node || typeof node !== "object") return false;
      if (selector === ".generated-review-card") return String(node.className || "").split(/\s+/).includes("generated-review-card");
      if (selector === 'input[type="checkbox"]') return node.tagName === "INPUT" && node.type === "checkbox";
      if (selector === ".repair-issue") return String(node.className || "").split(/\s+/).includes("repair-issue");
      if (selector === ".repair-note") return String(node.className || "").split(/\s+/).includes("repair-note");
      if (selector === ".repair-field-error") return String(node.className || "").split(/\s+/).includes("repair-field-error");
      if (selector === ".product-head strong") return node.tagName === "STRONG";
      return false;
    };
    const walk = (node) => {
      for (const child of node.children || []) {
        if (matchNode(child)) matches.push(child);
        walk(child);
      }
    };
    walk(this);
    return matches;
  }
}

function makeItem(seedId, overrides = {}) {
  return {
    seed_id: seedId,
    ozon_title: "Product " + seedId,
    selected_options: { color: seedId },
    generation_status: overrides.generation_status || "manual_review_required",
    ozon_reference_inputs: [{ reference_slot_index: 1, url: "https://example.test/ozon-" + seedId + ".jpg" }],
    supplier_source_images: ["https://example.test/sup-" + seedId + ".jpg"],
    image_job: overrides.image_job === undefined ? {
      job_id: "job-" + seedId,
      source: "image_task_package",
      status: overrides.job_status || "upload_only",
      package_status: overrides.job_status || "upload_only",
      media_revision: 1,
      review_approved: Boolean(overrides.review_approved),
      can_approve: overrides.can_approve !== undefined ? overrides.can_approve : !overrides.review_approved,
      can_repair: true,
      can_stop: false,
      can_resume: false,
      has_valid_grid_anchor: true,
      slots: [
        { slot_id: "slot-1", label: "主图", status: "accepted", accepted_path: "/tmp/" + seedId + "-1.png", file_url: "/api/batches/run-img-01/image-job/job-" + seedId + "/slot/slot-1/file", sha256: "abcdef1234567890", frozen: false, attempt_count: 1, repair_count: 0 },
      ],
    } : overrides.image_job,
  };
}

function makePayload(runId, items) {
  return {
    ok: true,
    data: {
      run_id: runId,
      items,
      source_counts: {
        ozon_reference_images: items.length,
        supplier_source_images: items.length,
        generated_images: items.length,
      },
      image_queue_summary: { total_products: items.length },
      image_gate: { ready: false, message: "审核中" },
    },
  };
}

async function flush() {
  for (let i = 0; i < 6; i++) {
    await new Promise((resolve) => setImmediate(resolve));
  }
}

function mountImageWorkspace({ initialUrl, fetchImpl, withNav = true }) {
  const byId = new Map();
  const getEl = (id) => {
    if (!byId.has(id)) byId.set(id, new FakeElement("div", id));
    return byId.get(id);
  };
  ["previousImageItem", "nextImageItem", "stopImageJob", "resumeImageJob", "approveImageJob", "submitImageRepairs", "copyImageControllerCommand"].forEach((id) => {
    byId.set(id, new FakeElement("button", id));
  });
  ["batchOverviewNav", "supplierReviewNav", "imageProcessingNav", "uploadDraftNav"].forEach((id) => {
    byId.set(id, new FakeElement("a", id));
  });
  getEl("imageControllerCommand").textContent = "python claim-next";

  const routeEls = ["home", "supplier-review", "media", "images", "upload"].map((route) => {
    const el = new FakeElement("a");
    el.dataset.wbRoute = route;
    return el;
  });
  const shellEl = new FakeElement("div");

  let currentUrl = new URL(initialUrl);
  const location = {
    get href() { return currentUrl.href; },
    get pathname() { return currentUrl.pathname; },
    get search() { return currentUrl.search; },
    get hash() { return currentUrl.hash; },
    setUrl(next) { currentUrl = new URL(next); },
  };
  const replaceCalls = [];
  const pushCalls = [];
  const history = {
    state: { keep: "orig-state" },
    replaceState(state, _title, url) {
      const next = new URL(String(url), currentUrl.href);
      currentUrl = next;
      replaceCalls.push({ state, href: next.href });
    },
    pushState(state, _title, url) {
      const next = new URL(String(url), currentUrl.href);
      currentUrl = next;
      pushCalls.push({ state, href: next.href });
    },
  };

  const windowListeners = new Map();
  const selectionEvents = [];
  const windowObj = {
    isSecureContext: false,
    addEventListener(type, fn) {
      const list = windowListeners.get(type) || [];
      list.push(fn);
      windowListeners.set(type, list);
    },
    dispatchEvent(event) {
      if (event.type === "wb:selection") {
        selectionEvents.push({ runId: event.detail.runId, seedId: event.detail.seedId });
      }
      for (const fn of windowListeners.get(event.type) || []) fn(event);
      return true;
    },
  };
  class CustomEvent {
    constructor(type, options = {}) {
      this.type = type;
      this.detail = options.detail;
    }
  }

  const storage = new Map();
  const localStorage = {
    getItem: (k) => (storage.has(k) ? storage.get(k) : null),
    setItem: (k, v) => storage.set(k, String(v)),
  };

  const documentObj = {
    documentElement: { dataset: { theme: "light", appearance: "light", frost: "standard" } },
    getElementById: (id) => getEl(id),
    createElement: (tag) => new FakeElement(tag),
    addEventListener() {},
    querySelector(sel) {
      if (sel === ".wb-shell") return shellEl;
      return null;
    },
    querySelectorAll(sel) {
      if (sel === ".wb-shell [data-wb-route]") return routeEls;
      if (sel === ".wb-shell [data-wb-admin]") return [];
      if (sel === ".wb-frost-opt") return [];
      return getEl("imageItems").querySelectorAll(sel);
    },
  };

  const intervals = [];
  const sandbox = {
    document: documentObj,
    window: windowObj,
    location,
    history,
    localStorage,
    URL,
    URLSearchParams,
    CustomEvent,
    navigator: {},
    fetch: fetchImpl,
    setInterval(fn, ms) {
      intervals.push({ fn, ms });
      return intervals.length;
    },
    clearInterval() {},
    console,
  };
  vm.createContext(sandbox);
  vm.runInContext(IMAGE_SCRIPT, sandbox);
  if (withNav) vm.runInContext(NAV_SCRIPT, sandbox);
  return {
    sandbox,
    getEl,
    routeEls,
    location,
    replaceCalls,
    pushCalls,
    selectionEvents,
    intervals,
    async tickPoll() {
      assert.equal(intervals.length, 1);
      await intervals[0].fn();
      await flush();
    },
    currentTitle() {
      const card = getEl("imageItems").children[0];
      if (!card) return "";
      const head = card.children[0];
      return head && head.children[0] ? head.children[0].textContent : "";
    },
  };
}

async function runAll() {
  // 1. Initial load honors in-batch seed_id, preserves other query params/hash, syncs top nav, no redundant history write.
  {
    let items = [makeItem("seed-1"), makeItem("seed-2"), makeItem("seed-3")];
    let responseRunId = "run-img-01";
    const postCalls = [];
    const env = mountImageWorkspace({
      initialUrl: "http://127.0.0.1:8080/batches/run-img-01/images?view=compact&seed_id=seed-2#gallery",
      fetchImpl: async (url, options = {}) => {
        if (options.method === "POST") {
          postCalls.push(url);
          items = items.map((item) => item.seed_id === "seed-2" ? makeItem("seed-2", { review_approved: true }) : item);
          return { ok: true, json: async () => ({ ok: true, data: {} }) };
        }
        assert.equal(url, "/api/batches/run-img-01/images");
        return { ok: true, json: async () => makePayload(responseRunId, items) };
      },
    });
    await flush();

    assert.equal(env.currentTitle(), "Product seed-2");
    assert.equal(env.getEl("imageItemPosition").textContent, "2 / 3");
    assert.equal(env.getEl("previousImageItem").disabled, false);
    assert.equal(env.getEl("nextImageItem").disabled, false);
    assert.equal(env.replaceCalls.length, 0);
    assert.equal(env.pushCalls.length, 0);
    assert.deepEqual(env.selectionEvents, [{ runId: "run-img-01", seedId: "seed-2" }]);
    assert.equal(env.routeEls[0].href, "/?run_id=run-img-01&seed_id=seed-2");
    assert.equal(env.routeEls[2].href, "/batches/run-img-01/media?seed_id=seed-2");
    assert.equal(env.routeEls[4].href, "/batches/run-img-01/upload?seed_id=seed-2");
    assert.equal(env.getEl("uploadDraftNav").href, "/batches/run-img-01/upload?seed_id=seed-2");

    // 2. Click Next -> seed-3, updates ONLY seed_id via replaceState (preserving view=compact & #gallery), dispatches wb:selection once, updates top nav.
    env.getEl("nextImageItem").click();
    assert.equal(env.currentTitle(), "Product seed-3");
    assert.equal(env.getEl("imageItemPosition").textContent, "3 / 3");
    assert.equal(env.getEl("nextImageItem").disabled, true);
    assert.equal(env.location.href, "http://127.0.0.1:8080/batches/run-img-01/images?view=compact&seed_id=seed-3#gallery");
    assert.equal(env.replaceCalls.length, 1);
    assert.deepEqual(env.replaceCalls[0].state, { keep: "orig-state" });
    assert.equal(env.pushCalls.length, 0);
    assert.deepEqual(env.selectionEvents, [
      { runId: "run-img-01", seedId: "seed-2" },
      { runId: "run-img-01", seedId: "seed-3" },
    ]);
    assert.equal(env.routeEls[2].href, "/batches/run-img-01/media?seed_id=seed-3");

    // Boundary re-render call at index 2 is a no-op (no DOM rebuild, no history spam, no duplicate wb:selection).
    const cardAtSeed3 = env.getEl("imageItems").children[0];
    env.sandbox.renderImageItemAt(99);
    assert.equal(env.getEl("imageItems").children[0], cardAtSeed3);
    assert.equal(env.replaceCalls.length, 1);
    assert.equal(env.selectionEvents.length, 2);

    // Click Previous -> back to seed-2.
    env.getEl("previousImageItem").click();
    assert.equal(env.currentTitle(), "Product seed-2");
    assert.equal(env.location.href, "http://127.0.0.1:8080/batches/run-img-01/images?view=compact&seed_id=seed-2#gallery");
    assert.equal(env.replaceCalls.length, 2);
    assert.equal(env.selectionEvents.length, 3);
    assert.deepEqual(env.selectionEvents[2], { runId: "run-img-01", seedId: "seed-2" });

    // 3. Auto-polling: unchanged payload -> zero churn.
    const cardBeforePoll = env.getEl("imageItems").children[0];
    await env.tickPoll();
    assert.equal(env.getEl("imageItems").children[0], cardBeforePoll);
    assert.equal(env.replaceCalls.length, 2);
    assert.equal(env.selectionEvents.length, 3);

    // Auto-polling: another product updates AND a new item is prepended before seed-2 -> stays on seed-2 (now 3 / 4), DOM card & focus preserved, zero history/event spam.
    items = [
      makeItem("seed-0", { generation_status: "pending", job_status: "pending" }),
      makeItem("seed-1", { generation_status: "in_progress", job_status: "in_progress" }),
      makeItem("seed-2"),
      makeItem("seed-3"),
    ];
    await env.tickPoll();
    assert.equal(env.currentTitle(), "Product seed-2");
    assert.equal(env.getEl("imageItemPosition").textContent, "3 / 4");
    assert.equal(env.getEl("imageItems").children[0], cardBeforePoll);
    assert.equal(env.replaceCalls.length, 2);
    assert.equal(env.selectionEvents.length, 3);

    // Auto-polling: cross-batch response is ignored cleanly.
    responseRunId = "run-other-99";
    items = [makeItem("foreign-1")];
    await env.tickPoll();
    assert.equal(env.currentTitle(), "Product seed-2");
    assert.equal(env.location.href, "http://127.0.0.1:8080/batches/run-img-01/images?view=compact&seed_id=seed-2#gallery");
    assert.equal(env.replaceCalls.length, 2);
    assert.equal(env.selectionEvents.length, 3);

    // Restore valid batch and verify original approve action targets selected seed-2 and stays on seed-2.
    responseRunId = "run-img-01";
    items = [makeItem("seed-0"), makeItem("seed-1"), makeItem("seed-2"), makeItem("seed-3")];
    env.getEl("approveImageJob").click();
    await flush();
    assert.deepEqual(postCalls, ["/api/batches/run-img-01/image-job/job-seed-2/approve"]);
    assert.equal(env.currentTitle(), "Product seed-2");
    assert.equal(env.getEl("approveImageJob").textContent, "本件 8 张已本地确认");
    assert.equal(env.replaceCalls.length, 2);
    assert.equal(env.selectionEvents.length, 3);

    // Auto-polling: selected seed-2 removed from batch -> falls back to valid in-batch item, updates URL & dispatches wb:selection.
    items = [makeItem("seed-0"), makeItem("seed-1"), makeItem("seed-3")];
    await env.tickPoll();
    assert.equal(env.currentTitle(), "Product seed-3");
    assert.equal(env.getEl("imageItemPosition").textContent, "3 / 3");
    assert.equal(env.location.href, "http://127.0.0.1:8080/batches/run-img-01/images?view=compact&seed_id=seed-3#gallery");
    assert.equal(env.replaceCalls.length, 3);
    assert.equal(env.selectionEvents.length, 4);
    assert.deepEqual(env.selectionEvents[3], { runId: "run-img-01", seedId: "seed-3" });

    // popstate to in-batch seed-1 switches item without pushState and syncs wb:selection.
    env.location.setUrl("http://127.0.0.1:8080/batches/run-img-01/images?view=compact&seed_id=seed-1#gallery");
    env.sandbox.window.dispatchEvent({ type: "popstate" });
    assert.equal(env.currentTitle(), "Product seed-1");
    assert.equal(env.getEl("imageItemPosition").textContent, "2 / 3");
    assert.equal(env.pushCalls.length, 0);
    assert.equal(env.replaceCalls.length, 3);
    assert.deepEqual(env.selectionEvents[4], { runId: "run-img-01", seedId: "seed-1" });
  }

  // 4. Premature prev/next click before initial fetch finishes does not clobber URL seed_id; stale out-of-order poll cannot overwrite newer forced load.
  {
    const resolvers = [];
    const env = mountImageWorkspace({
      initialUrl: "http://127.0.0.1:8080/batches/run-img-01/images?seed_id=seed-2&mode=full",
      fetchImpl: () => new Promise((resolve) => resolvers.push(resolve)),
    });
    // Click next/prev while initial fetch is still pending.
    env.getEl("nextImageItem").click();
    env.getEl("previousImageItem").click();
    assert.equal(env.location.href, "http://127.0.0.1:8080/batches/run-img-01/images?seed_id=seed-2&mode=full");
    assert.equal(env.replaceCalls.length, 0);
    // Overlapping auto-poll while initial request is in-flight is skipped.
    await env.tickPoll();
    assert.equal(resolvers.length, 1);

    // Resolve initial load -> lands on seed-2.
    resolvers.shift()({ ok: true, json: async () => makePayload("run-img-01", [makeItem("seed-1"), makeItem("seed-2")]) });
    await flush();
    assert.equal(env.currentTitle(), "Product seed-2");

    // Start slow auto-poll (#1), then supersede with forced load (#2) that resolves first, then resolve stale #1 late.
    const pollPromise = env.intervals[0].fn();
    assert.equal(resolvers.length, 1);
    const staleResolve = resolvers.shift();
    const forcedPromise = env.sandbox.loadWorkspace(true);
    assert.equal(resolvers.length, 1);
    const freshResolve = resolvers.shift();
    freshResolve({ ok: true, json: async () => makePayload("run-img-01", [makeItem("seed-1"), makeItem("seed-2", { review_approved: true })]) });
    await forcedPromise;
    assert.equal(env.getEl("approveImageJob").textContent, "本件 8 张已本地确认");

    staleResolve({ ok: true, json: async () => makePayload("run-img-01", [makeItem("seed-1"), makeItem("seed-2", { review_approved: false })]) });
    await pollPromise;
    assert.equal(env.getEl("approveImageJob").textContent, "本件 8 张已本地确认");
    assert.equal(env.currentTitle(), "Product seed-2");
  }

  // 5. Initial fallback when seed_id is absent or cross-batch/non-existent.
  for (const startUrl of [
    "http://127.0.0.1:8080/batches/run-img-01/images?tab=review",
    "http://127.0.0.1:8080/batches/run-img-01/images?seed_id=foreign-seed&tab=review",
  ]) {
    const env = mountImageWorkspace({
      initialUrl: startUrl,
      fetchImpl: async () => ({ ok: true, json: async () => makePayload("run-img-01", [makeItem("seed-a"), makeItem("seed-b")]) }),
    });
    await flush();
    assert.equal(env.currentTitle(), "Product seed-a");
    assert.equal(env.getEl("imageItemPosition").textContent, "1 / 2");
    const parsed = new URL(env.location.href);
    assert.equal(parsed.searchParams.get("seed_id"), "seed-a");
    assert.equal(parsed.searchParams.get("tab"), "review");
    assert.equal(env.replaceCalls.length, 1);
    assert.equal(env.pushCalls.length, 0);
    assert.deepEqual(env.selectionEvents, [{ runId: "run-img-01", seedId: "seed-a" }]);
    assert.equal(env.routeEls[2].href, "/batches/run-img-01/media?seed_id=seed-a");
  }

  // 5. Empty data safety + delayed population honoring initial requested seed_id.
  {
    let items = [];
    const env = mountImageWorkspace({
      initialUrl: "http://127.0.0.1:8080/batches/run-img-01/images?seed_id=seed-late&keep=1",
      fetchImpl: async () => ({ ok: true, json: async () => makePayload("run-img-01", items) }),
    });
    await flush();
    assert.equal(env.getEl("imageItemPosition").textContent, "0 / 0");
    assert.equal(env.getEl("previousImageItem").disabled, true);
    assert.equal(env.getEl("nextImageItem").disabled, true);
    assert.equal(env.getEl("approveImageJob").disabled, true);
    assert.equal(env.getEl("submitImageRepairs").disabled, true);
    assert.equal(env.location.href, "http://127.0.0.1:8080/batches/run-img-01/images?keep=1");
    assert.equal(env.replaceCalls.length, 1);
    assert.equal(env.pushCalls.length, 0);
    assert.deepEqual(env.selectionEvents, [{ runId: "run-img-01", seedId: "" }]);
    assert.equal(env.routeEls[2].href, "/batches/run-img-01/media");

    // Repeated empty poll does not spam history or wb:selection.
    await env.tickPoll();
    assert.equal(env.replaceCalls.length, 1);
    assert.equal(env.selectionEvents.length, 1);

    // Batch later populates with seed-late -> selects seed-late automatically.
    items = [makeItem("seed-first"), makeItem("seed-late")];
    await env.tickPoll();
    assert.equal(env.currentTitle(), "Product seed-late");
    assert.equal(env.getEl("imageItemPosition").textContent, "2 / 2");
    assert.equal(env.location.href, "http://127.0.0.1:8080/batches/run-img-01/images?keep=1&seed_id=seed-late");
    assert.equal(env.replaceCalls.length, 2);
    assert.deepEqual(env.selectionEvents, [
      { runId: "run-img-01", seedId: "" },
      { runId: "run-img-01", seedId: "seed-late" },
    ]);
    assert.equal(env.routeEls[2].href, "/batches/run-img-01/media?seed_id=seed-late");
  }
}

runAll().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
"""
        script = (
            harness
            .replace("__IMAGE_SCRIPT__", json.dumps(image_script))
            .replace("__NAV_SCRIPT__", json.dumps(nav_script))
        )
        completed = subprocess.run(
            [shutil.which("node"), "-"],
            input=script,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=15,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr or completed.stdout)


if __name__ == "__main__":
    unittest.main()
