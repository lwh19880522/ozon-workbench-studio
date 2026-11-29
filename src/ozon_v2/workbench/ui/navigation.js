(() => {
  "use strict";
  const THEME_KEY = "ozon_v2_ui_theme";
  const FROST_KEY = "ozon_v2_ui_frost";
  const RUN_KEY = "ozon_v2_workbench_run_id";

  const routes = document.querySelectorAll(".wb-shell [data-wb-route]");
  const adminLinks = document.querySelectorAll(".wb-shell [data-wb-admin]");
  const runChip = document.getElementById("wb-run-chip");
  const parts = location.pathname.split("/").filter(Boolean);
  const query = new URLSearchParams(location.search);
  const pathRun = parts[0] === "batches" && parts.length === 3 ? decodeURIComponent(parts[1]) : "";
  const queryRun = query.get("run_id") || "";
  let run = pathRun || queryRun;
  if (run) {
    try { localStorage.setItem(RUN_KEY, run); } catch (_) {}
  } else {
    try { run = localStorage.getItem(RUN_KEY) || ""; } catch (_) { run = ""; }
  }
  let seed = query.get("seed_id") || "";
  const page = !parts.length ? "home" : (parts[0] === "batches" && parts.length === 3 ? parts[2] : "");
  const adminPage = parts.length === 1 ? parts[0] : "";

  function refresh() {
    const currentParams = new URLSearchParams(location.search);
    const currentSeed = currentParams.get("seed_id") || seed;
    const urlRun = parts[0] === "batches" && parts.length === 3
      ? decodeURIComponent(parts[1])
      : (currentParams.get("run_id") || "");
    if (urlRun && urlRun !== run) {
      run = urlRun;
      try { localStorage.setItem(RUN_KEY, run); } catch (_) {}
    }

    if (runChip) {
      if (run) {
        runChip.hidden = false;
        runChip.textContent = "批次 " + run;
        runChip.title = "当前批次：" + run;
      } else {
        runChip.hidden = true;
        runChip.textContent = "";
      }
    }

    routes.forEach(link => {
      const route = link.dataset.wbRoute;
      const isActive = page === route && !link.classList.contains("wb-brand");
      if (isActive) {
        link.setAttribute("aria-current", "page");
        link.classList.add("active");
      } else {
        link.removeAttribute("aria-current");
        link.classList.remove("active");
      }
      if (route !== "home" && !run) {
        link.removeAttribute("href");
        link.setAttribute("aria-disabled", "true");
        return;
      }
      const parameters = new URLSearchParams();
      if (route === "home" && run) parameters.set("run_id", run);
      if (currentSeed && run) parameters.set("seed_id", currentSeed);
      const dest = route === "home" ? "/" : "/batches/" + encodeURIComponent(run) + "/" + route;
      link.href = dest + (parameters.size ? "?" + parameters.toString() : "");
      link.removeAttribute("aria-disabled");
    });

    adminLinks.forEach(link => {
      const isCurrent = adminPage && link.dataset.wbAdmin === adminPage;
      if (isCurrent) {
        link.setAttribute("aria-current", "page");
        link.classList.add("active");
      } else {
        link.removeAttribute("aria-current");
        link.classList.remove("active");
      }
    });
  }

  function applyTheme(theme) {
    const next = theme === "dark" ? "dark" : "light";
    document.documentElement.dataset.theme = next;
    document.documentElement.dataset.appearance = next;
    try { localStorage.setItem(THEME_KEY, next); } catch (_) {}
    const btn = document.getElementById("wb-theme-toggle");
    if (btn) {
      const label = next === "dark" ? "切换浅色外观" : "切换深色外观";
      btn.setAttribute("aria-label", label);
      btn.title = label;
      btn.setAttribute("aria-pressed", String(next === "dark"));
    }
  }

  function applyFrost(frost) {
    const next = ["clear", "standard", "heavy"].includes(frost) ? frost : "standard";
    document.documentElement.dataset.frost = next;
    try { localStorage.setItem(FROST_KEY, next); } catch (_) {}
    document.querySelectorAll(".wb-frost-opt").forEach(btn => {
      const active = btn.dataset.wbFrost === next;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-pressed", String(active));
    });
  }

  const themeBtn = document.getElementById("wb-theme-toggle");
  if (themeBtn) {
    themeBtn.addEventListener("click", () => {
      const current = document.documentElement.dataset.theme === "dark" ? "dark" : "light";
      applyTheme(current === "dark" ? "light" : "dark");
    });
  }

  document.querySelectorAll(".wb-frost-opt").forEach(btn => {
    btn.addEventListener("click", () => applyFrost(btn.dataset.wbFrost));
  });

  window.addEventListener("wb:selection", event => {
    if (event.detail) {
      if (event.detail.runId) {
        run = event.detail.runId;
        try { localStorage.setItem(RUN_KEY, run); } catch (_) {}
      }
      if ("seedId" in event.detail) seed = event.detail.seedId || "";
    }
    refresh();
  });

  const shell = document.querySelector(".wb-shell");
  if (shell) {
    shell.addEventListener("pointerdown", refresh);
    shell.addEventListener("focusin", refresh);
  }
  const mast = document.querySelector(".wb-mast");
  const menu = mast ? mast.querySelector("details.wb-menu") : null;
  if (menu) {
    document.addEventListener("click", event => { if (!menu.contains(event.target)) menu.open = false; });
    menu.addEventListener("keydown", event => {
      if (event.key === "Escape") {
        menu.open = false;
        const summary = menu.querySelector("summary");
        if (summary) summary.focus();
      }
    });
  }

  applyTheme(document.documentElement.dataset.theme || "light");
  applyFrost(document.documentElement.dataset.frost || "standard");
  refresh();
})();
