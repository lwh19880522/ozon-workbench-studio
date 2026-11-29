from __future__ import annotations

import fnmatch
import re
import shutil
import subprocess
import tomllib
import unittest
from pathlib import Path

from ozon_v2.workbench.local_server import (
    build_home_html,
    build_image_workspace_html,
    build_operations_page_html,
    build_supplier_review_html,
    build_upload_workspace_html,
)
from ozon_v2.workbench.media_proof_ui import build_media_proof_html
from ozon_v2.workbench.runtime_capsule import inject_runtime_capsule
from ozon_v2.workbench.workspace_ui import apply_workspace_ui, ui_resource


class WorkspaceUiShellTests(unittest.TestCase):
    def _render_through_shell(self, raw_html: str, request_path: str) -> str:
        return apply_workspace_ui(inject_runtime_capsule(raw_html), request_path)

    def test_all_production_pages_share_unified_neon_frosted_shell_without_demo_data(self) -> None:
        run_id = "wb-fixture-shell"
        pages = [
            ("/", build_home_html()),
            (f"/batches/{run_id}/supplier-review", build_supplier_review_html(run_id)),
            (f"/batches/{run_id}/media", build_media_proof_html(run_id)),
            (f"/batches/{run_id}/images", build_image_workspace_html(run_id)),
            (f"/batches/{run_id}/upload", build_upload_workspace_html(run_id)),
            ("/batches", build_operations_page_html("batches")),
            ("/products", build_operations_page_html("products")),
            ("/store", build_operations_page_html("store")),
            ("/diagnostics", build_operations_page_html("diagnostics")),
            ("/settings", build_operations_page_html("settings")),
        ]

        for path, raw in pages:
            doc = self._render_through_shell(raw, path)
            with self.subTest(path=path):
                self.assertEqual(doc.count('id="workspace-boot"'), 1)
                self.assertEqual(doc.count('id="workspace-theme"'), 1)
                self.assertEqual(doc.count('id="ozonRuntimeCapsule"'), 1)
                self.assertIn('class="wb-viewport"', doc)
                self.assertIn('class="wb-shell"', doc)
                self.assertIn('class="wb-mast"', doc)
                self.assertIn('class="wb-rail"', doc)
                self.assertIn('class="wb-frost-switch"', doc)
                self.assertIn('id="wb-theme-toggle"', doc)
                self.assertIn("frost-space-canvas", doc)
                for route in ("home", "supplier-review", "media", "images", "upload"):
                    self.assertIn(f'data-wb-route="{route}"', doc)
                # Ensure no demo fixture leakage anywhere in production output
                for demo_token in ("fixture-product-title", "本地演示", "演示-01"):
                    self.assertNotIn(demo_token, doc)

    def test_critical_page_ids_and_deep_link_hooks_are_preserved(self) -> None:
        run_id = "wb-check-01"
        home = self._render_through_shell(build_home_html(), "/")
        self.assertEqual(home.count('id="wb-desk"'), 1)
        self.assertLess(home.index('id="runConsole"'), home.index('id="batchControls"'))
        for token in (
            'id="wb-search"',
            'id="wb-filter"',
            'id="runConsole"',
            'id="toggleDiagnostics"',
            'id="openStoreBinding"',
            'id="diagnosticsPanel"',
            'id="storeBindingPanel"',
            'id="currentWork"',
            'id="workNext"',
            'id="ozonCollectionProgress"',
            'class="app-shell"',
            'class="sidebar"',
            'class="topbar"',
            'class="workspace"',
            '运营工作台',
            '图片处理 ↗',
        ):
            self.assertIn(token, home)
        self.assertNotIn('/api/batches/clear', home)

        settings = self._render_through_shell(build_operations_page_html("settings"), "/settings")
        self.assertIn('data-wb-route="home"', settings)
        self.assertNotIn('id="wb-desk"', settings)
        self.assertIn('/api/batches/clear', settings)

        images = self._render_through_shell(build_image_workspace_html(run_id), f"/batches/{run_id}/images")
        for element_id in (
            'id="imageItems"',
            'id="imageControllerCommand"',
            'id="copyImageControllerCommand"',
            'id="approveImageJob"',
            'id="submitImageRepairs"',
            'id="stopImageJob"',
            'id="resumeImageJob"',
            'id="previousImageItem"',
            'id="nextImageItem"',
        ):
            self.assertIn(element_id, images)
        self.assertIn('new CustomEvent("wb:selection"', images)
        self.assertIn('searchParams.get("seed_id")', images)

        media = self._render_through_shell(build_media_proof_html(run_id), f"/batches/{run_id}/media")
        self.assertIn('id="cmp-range"', media)
        self.assertIn('id="cmp-images"', media)

        upload = self._render_through_shell(build_upload_workspace_html(run_id), f"/batches/{run_id}/upload")
        self.assertIn('id="pricingWorkspace"', upload)
        self.assertIn('id="draftItems"', upload)
        self.assertIn('id="batchUploadProducts"', upload)
        self.assertIn('id="productEvidenceFocus"', upload)

    @unittest.skipUnless(shutil.which("node"), "Node is required for JS verification")
    def test_navigation_js_preserves_batch_seed_and_switches_frost_and_theme(self) -> None:
        script = r"""
const assert = require("node:assert/strict");
class ClassList {
  constructor() { this.set = new Set(); }
  add(c) { this.set.add(c); }
  remove(c) { this.set.delete(c); }
  toggle(c, force) { if (force) this.set.add(c); else this.set.delete(c); }
  contains(c) { return this.set.has(c); }
}
class El {
  constructor(tag, attrs = {}) {
    this.tag = tag; this.dataset = {}; this.attrs = {}; this.events = {}; this.classList = new ClassList();
    this.hidden = false; this.textContent = ""; this.href = "";
    for (const [k, v] of Object.entries(attrs)) {
      if (k.startsWith("data-")) {
        const camel = k.slice(5).replace(/-([a-z])/g, (_, ch) => ch.toUpperCase());
        this.dataset[camel] = v;
      } else this.attrs[k] = v;
    }
  }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  getAttribute(k) { return this.attrs[k]; }
  removeAttribute(k) { delete this.attrs[k]; if (k === "href") this.href = ""; }
  addEventListener(type, fn) { (this.events[type] ||= []).push(fn); }
  click() { (this.events.click || []).forEach(fn => fn({ target: this })); }
  contains() { return false; }
  querySelector() { return null; }
}
const routeEls = ["home", "supplier-review", "media", "images", "upload"].map(r => new El("a", { "data-wb-route": r }));
const railRouteEls = ["home", "supplier-review", "media", "images", "upload"].map(r => new El("a", { "data-wb-route": r }));
const frostEls = ["clear", "standard", "heavy"].map(f => new El("button", { "data-wb-frost": f }));
const themeBtn = new El("button", { id: "wb-theme-toggle" });
const runChip = new El("span", { id: "wb-run-chip" });
const shellEl = new El("div");
const storage = new Map();
const localStorage = { getItem: k => storage.has(k) ? storage.get(k) : null, setItem: (k, v) => storage.set(k, String(v)) };
const winEvents = {};
const window = { addEventListener(t, fn) { (winEvents[t] ||= []).push(fn); } };
const document = {
  documentElement: { dataset: { theme: "light", appearance: "light", frost: "standard" } },
  querySelectorAll(sel) {
    if (sel === ".wb-shell [data-wb-route]") return [...routeEls, ...railRouteEls];
    if (sel === ".wb-shell [data-wb-admin]") return [];
    if (sel === ".wb-frost-opt") return frostEls;
    return [];
  },
  querySelector(sel) { return sel === ".wb-shell" ? shellEl : null; },
  getElementById(id) {
    if (id === "wb-theme-toggle") return themeBtn;
    if (id === "wb-run-chip") return runChip;
    return null;
  },
  addEventListener() {},
};
let location = { pathname: "/batches/run-42/images", search: "?seed_id=seed-9" };
""" + ui_resource("navigation.js") + r"""
assert.equal(routeEls[3].getAttribute("aria-current"), "page");
assert.equal(railRouteEls[3].getAttribute("aria-current"), "page");
assert.equal(routeEls[0].href, "/?run_id=run-42&seed_id=seed-9");
assert.equal(routeEls[4].href, "/batches/run-42/upload?seed_id=seed-9");
assert.equal(storage.get("ozon_v2_workbench_run_id"), "run-42");
assert.equal(runChip.hidden, false);
assert.equal(runChip.textContent, "批次 run-42");

// Switch seed via wb:selection event
location = { pathname: "/batches/run-42/images", search: "" };
(winEvents["wb:selection"] || []).forEach(fn => fn({ detail: { runId: "run-42", seedId: "seed-77" } }));
assert.equal(routeEls[2].href, "/batches/run-42/media?seed_id=seed-77");
assert.equal(routeEls[0].href, "/?run_id=run-42&seed_id=seed-77");

// Toggle frost & dark theme
frostEls[0].click();
assert.equal(document.documentElement.dataset.frost, "clear");
assert.equal(storage.get("ozon_v2_ui_frost"), "clear");
themeBtn.click();
assert.equal(document.documentElement.dataset.theme, "dark");
assert.equal(storage.get("ozon_v2_ui_theme"), "dark");
"""
        result = subprocess.run(
            [shutil.which("node"), "-"],
            input=script,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=15,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    @unittest.skipUnless(shutil.which("node"), "Node is required for JS syntax verification")
    def test_inline_scripts_on_all_pages_parse_cleanly(self) -> None:
        run_id = "wb-syntax-check"
        pages = [
            ("/", build_home_html()),
            (f"/batches/{run_id}/supplier-review", build_supplier_review_html(run_id)),
            (f"/batches/{run_id}/media", build_media_proof_html(run_id)),
            (f"/batches/{run_id}/images", build_image_workspace_html(run_id)),
            (f"/batches/{run_id}/upload", build_upload_workspace_html(run_id)),
            ("/batches", build_operations_page_html("batches")),
        ]
        for path, raw in pages:
            doc = self._render_through_shell(raw, path)
            scripts = re.findall(r"<script[^>]*>(.*?)</script>", doc, flags=re.S)
            self.assertGreaterEqual(len(scripts), 2, f"Expected scripts on {path}")
            for index, code in enumerate(scripts):
                if not code.strip():
                    continue
                res = subprocess.run(
                    [shutil.which("node"), "--check"],
                    input=code,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    timeout=15,
                )
                self.assertEqual(res.returncode, 0, f"Syntax error in script #{index} on {path}:\n{res.stderr}")

    def test_pyproject_packages_all_workbench_ui_assets(self) -> None:
        root = Path(__file__).resolve().parents[1]
        pyproject = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
        patterns = pyproject["tool"]["setuptools"]["package-data"]["ozon_v2.workbench"]
        workbench_dir = root / "src" / "ozon_v2" / "workbench"
        for subdir in ("ui", "media_proof_assets"):
            for asset in (workbench_dir / subdir).iterdir():
                if not asset.is_file():
                    continue
                rel = f"{subdir}/{asset.name}"
                self.assertTrue(
                    any(fnmatch.fnmatch(rel, pat) for pat in patterns),
                    f"{rel} is not covered by pyproject.toml package-data: {patterns}",
                )


if __name__ == "__main__":
    unittest.main()
