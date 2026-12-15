/**
 * paw-bridge.js — injected ahead of the embedded engine console bundle.
 *
 * The parent supplies a short-lived host context handoff. This also works
 * when a desktop WebView serves the host API and plugin document from
 * different origins, where parent localStorage is intentionally unavailable.
 *
 * This file is copied verbatim by scripts/update-data-console.sh; it must stay
 * dependency-free, classic-script (non-module) JavaScript.
 */
(function () {
  "use strict";

  var API_PREFIX = "/api/qwenpaw-data/";
  var TOKEN_KEY = "qwenpaw_auth_token";
  var CONTEXT_CONSOLE_URL =
    "/api/frontend_plugin/qwenpaw-data/files/ui/dist/context-console/index.html#";
  var handoffNonce = new URLSearchParams(window.location.search).get(
    "paw_handoff",
  );
  var delegatedToken = "";
  var delegatedWorkspace = "";

  // The embed bundle reads its API base and DataBridge entry from this global,
  // so publish it before the module bundle executes.
  var consoleConfig = window.QWENPAW_DATA_CONSOLE || {};
  window.QWENPAW_DATA_CONSOLE = Object.assign({}, consoleConfig, {
    api_base_url: API_PREFIX + "engine",
    auth: { mode: "host", api_base_url: API_PREFIX + "identity", login_url: "/" },
    capabilities: Object.assign({}, consoleConfig.capabilities, {
      contextConsole: true,
      channels: false,
      mcpHub: false,
    }),
    databridge: Object.assign({}, consoleConfig.databridge, {
      base_path: CONTEXT_CONSOLE_URL,
      api_base_url: API_PREFIX + "context",
      open_in_console: true,
    }),
  });

  function workspaceId() {
    if (delegatedWorkspace) return delegatedWorkspace;
    try {
      return window.parent.QwenPaw.host.getSelectedAgentId() || "default";
    } catch (error) {
      return "default";
    }
  }

  function hostToken() {
    if (delegatedToken) return delegatedToken;
    try {
      return window.localStorage.getItem(TOKEN_KEY) || "";
    } catch (error) {
      return "";
    }
  }

  window.addEventListener("message", function (event) {
    var data = event.data;
    if (
      event.source !== window.parent ||
      !handoffNonce ||
      !data ||
      data.type !== "qwenpaw-data-host-context" ||
      data.nonce !== handoffNonce
    ) {
      return;
    }
    delegatedWorkspace =
      typeof data.workspace_id === "string" && data.workspace_id
        ? data.workspace_id
        : "default";
    delegatedToken = typeof data.token === "string" ? data.token : "";
  });

  function needsHostAuth(url) {
    try {
      var resolved = new URL(url, window.location.href);
      return (
        resolved.origin === window.location.origin &&
        resolved.pathname.indexOf(API_PREFIX) === 0
      );
    } catch (error) {
      return false;
    }
  }

  // --- fetch ---------------------------------------------------------------
  var originalFetch = window.fetch;
  if (typeof originalFetch === "function") {
    window.fetch = function (input, init) {
      var url =
        typeof input === "string"
          ? input
          : input && typeof input.url === "string"
            ? input.url
            : "";
      var token = hostToken();
      if (needsHostAuth(url)) {
        var headers = new Headers(
          (init && init.headers) ||
            (input && typeof input.url === "string" ? input.headers : undefined),
        );
        if (token && !headers.has("Authorization")) {
          headers.set("Authorization", "Bearer " + token);
        }
        if (!headers.has("X-Agent-Id")) headers.set("X-Agent-Id", workspaceId());
        init = Object.assign({}, init, { headers: headers });
      }
      return originalFetch.call(this, input, init);
    };
  }

  // --- XMLHttpRequest ------------------------------------------------------
  var xhrProto = window.XMLHttpRequest && window.XMLHttpRequest.prototype;
  if (xhrProto) {
    var originalOpen = xhrProto.open;
    var originalSend = xhrProto.send;
    var originalSetHeader = xhrProto.setRequestHeader;

    xhrProto.open = function (method, url) {
      this.__pawNeedsHostAuth = needsHostAuth(url);
      this.__pawHasAuthHeader = false;
      this.__pawHasAgentHeader = false;
      return originalOpen.apply(this, arguments);
    };

    xhrProto.setRequestHeader = function (name, value) {
      if (String(name).toLowerCase() === "authorization") {
        this.__pawHasAuthHeader = true;
      }
      if (String(name).toLowerCase() === "x-agent-id") {
        this.__pawHasAgentHeader = true;
      }
      return originalSetHeader.call(this, name, value);
    };

    xhrProto.send = function () {
      var token = hostToken();
      if (this.__pawNeedsHostAuth && !this.__pawHasAgentHeader) {
        originalSetHeader.call(this, "X-Agent-Id", workspaceId());
      }
      if (token && this.__pawNeedsHostAuth && !this.__pawHasAuthHeader) {
        originalSetHeader.call(this, "Authorization", "Bearer " + token);
      }
      return originalSend.apply(this, arguments);
    };
  }
})();
