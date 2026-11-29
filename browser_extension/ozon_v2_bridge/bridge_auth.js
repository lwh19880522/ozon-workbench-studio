"use strict";

// Runs only in the bridge's isolated content scripts and its service worker.
globalThis.ozonV2BridgeFetch = (() => {
  const canonical = "http://127.0.0.1:8765";
  const localPage = typeof location !== "undefined" && ["http://localhost:8765", canonical].includes(location.origin);
  const server = localPage ? location.origin : canonical;
  let token = "";
  let pending = null;
  function refresh() {
    if (!pending) {
      pending = (async () => {
        if (typeof window !== "undefined" && location.origin !== server && location.origin !== "http://localhost:8765") {
          const result = await chrome.runtime.sendMessage({ type: "ozon_v2_bridge_session" });
          if (!result || !result.token) throw new Error("请重新加载工作台采集扩展。");
          return result.token;
        }
        const response = await fetch(server + "/api/session/bridge-token", {
          headers: { "X-Ozon-Client": "bridge" }, cache: "no-store", redirect: "error",
        });
        if (!response.ok) throw new Error("工作台采集会话不可用。");
        return (await response.json()).token;
      })().finally(() => { pending = null; });
    }
    return pending;
  }
  return async function bridgeFetch(input, options = {}) {
    const url = new URL(input, server);
    if (url.origin !== server) throw new Error("只允许请求本机工作台。");
    const request = () => fetch(url.href, {
      ...options, redirect: "error",
      headers: { ...options.headers, ...(token ? { "X-Ozon-Token": token } : {}) },
    });
    let response = await request();
    if (response.status === 403 && response.headers.get("X-Ozon-Challenge") === "token") {
      token = await refresh();
      response = await request();
    }
    return response;
  };
})();
