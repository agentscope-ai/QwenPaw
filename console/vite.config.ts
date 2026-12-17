/// <reference types="vitest" />
import { defineConfig, loadEnv, type Plugin } from "vite";
import react from "@vitejs/plugin-react";
import path from "path";
import { startupMonitorPlugin } from "./scripts/startup-monitor-plugin";
import {
  chatScrollPolicyOptimizer,
  chatScrollPolicyPlugin,
} from "./scripts/chat-scroll-policy-plugin";
import {
  chatSubmitGuardOptimizer,
  chatSubmitGuardPlugin,
} from "./scripts/chat-submit-guard-plugin";
import { normalizeConsoleBasename } from "./src/utils/consoleBasename";

// Vitest-only plugin: transforms .css imports inside node_modules to empty
// stubs. This prevents errors from packages like @agentscope-ai/icons that
// import CSS.
//
// It must never run for real builds: stubbing node_modules CSS also strips
// monaco-editor's stylesheet, which makes the hidden `.monaco-editor
// .inputarea` textarea render with browser default styles (a big white box
// over the code) and breaks cursor positioning in Coding Mode (issue #6547).
const cssStubPlugin: Plugin = {
  name: "css-stub",
  transform(_code: string, id: string) {
    if (id.includes("node_modules") && id.endsWith(".css")) {
      return { code: "export default {}" };
    }
  },
};

export default defineConfig(({ command, mode }) => {
  // Vitest resolves the config as a dev server (`serve`) with mode "test",
  // while `vite build --mode test` is a real build that needs real CSS.
  const isVitest = command === "serve" && mode === "test";
  const env = loadEnv(mode, process.cwd(), "");
  const desktop = mode === "tauri";
  // Empty = same-origin; frontend and backend served together, no hardcoded host.
  // Use a dedicated Vite-prefixed key so unrelated shell BASE_URL values don't leak into the build.
  const apiBaseUrl = env.VITE_API_BASE_URL ?? "";
  const consoleBasename = env.VITE_CONSOLE_BASENAME?.trim();

  return {
    // The server-injected document base resolves these relative entry assets.
    base: desktop
      ? "/"
      : consoleBasename
      ? `${normalizeConsoleBasename(consoleBasename)}/`
      : "./",
    define: {
      VITE_API_BASE_URL: JSON.stringify(desktop ? "" : apiBaseUrl),
      TOKEN: JSON.stringify(env.TOKEN || ""),
      MOBILE: false,
    },
    plugins: [
      react(),
      startupMonitorPlugin(desktop ? "" : apiBaseUrl),
      {
        name: "console-host-document",
        transformIndexHtml(html: string) {
          const base =
            !desktop && consoleBasename
              ? `${normalizeConsoleBasename(consoleBasename)}/`
              : "/";
          const baseTag =
            base === "/" ? '<base href="/" />' : `<base href="${base}">`;
          return html.replace(
            '<base href="/" />',
            `${baseTag}<meta name="qwenpaw-console-protocol" content="1">`,
          );
        },
      } satisfies Plugin,
      chatScrollPolicyPlugin,
      chatSubmitGuardPlugin,
      ...(desktop
        ? [
            {
              name: "desktop-document",
              configureServer(server) {
                server.middlewares.use((req, _res, next) => {
                  // Keep reloads and login redirects in the desktop client in dev.
                  if (
                    req.headers.accept?.includes("text/html") &&
                    !req.url?.startsWith("/api/")
                  )
                    req.url = "/tauri.html";
                  next();
                });
              },
            } satisfies Plugin,
          ]
        : []),
      ...(isVitest ? [cssStubPlugin] : []),
    ],
    css: {
      modules: {
        localsConvention: "camelCase",
        generateScopedName: "[name]__[local]__[hash:base64:5]",
      },
      preprocessorOptions: {
        less: {
          javascriptEnabled: true,
        },
      },
    },
    resolve: {
      alias: {
        "@": path.resolve(__dirname, "./src"),
      },
    },
    server: {
      host: "0.0.0.0",
      port: 5173,
      proxy: {
        "/api": {
          target: /^https?:\/\//i.test(apiBaseUrl)
            ? apiBaseUrl
            : "http://localhost:8088",
          changeOrigin: false,
        },
      },
    },
    test: {
      globals: true,
      environment: "jsdom",
      testTimeout: 15_000,
      setupFiles: ["./src/test/setup.ts"],
      css: true,
      // Keep large vendor packages external to the unit-test transform.
      // Chat resolves to the installed SDK; real integration is verified in
      // the browser against the configured backend and model.
      deps: {
        inline: [/@agentscope-ai\/(?!icons|chat|design)/],
      },
      alias: [
        // Shared optional-plugin sources resolve dependencies from this test
        // installation, even when neither plugin has its own node_modules.
        {
          find: /^react$/,
          replacement: path.resolve(__dirname, "node_modules/react/index.js"),
        },
        {
          find: /^lucide-react$/,
          replacement: path.resolve(
            __dirname,
            "node_modules/lucide-react/dist/esm/lucide-react.js",
          ),
        },
        {
          find: /^@qwenpaw\/plugin-sdk$/,
          replacement: path.resolve(
            __dirname,
            "../src/qwenpaw/plugins/frontend/index.js",
          ),
        },
        // Resolve the beta's real ESM entry for Vitest, without masking SDK subpaths.
        {
          find: /^@agentscope-ai\/chat$/,
          replacement: path.resolve(
            __dirname,
            "node_modules/@agentscope-ai/chat/lib/index.js",
          ),
        },
        {
          find: /^@agentscope-ai\/design$/,
          replacement: path.resolve(__dirname, "src/test/design-mock.ts"),
        },
        {
          find: "@agentscope-ai/icons",
          replacement: path.resolve(__dirname, "src/test/icons-mock.ts"),
        },
        {
          find: "@tauri-apps/api/core",
          replacement: path.resolve(__dirname, "src/test/tauri-mock.ts"),
        },
        {
          find: "@tauri-apps/plugin-dialog",
          replacement: path.resolve(__dirname, "src/test/tauri-mock.ts"),
        },
      ],
      exclude: [
        "**/node_modules/**",
        "**/dist/**",
        // legacy tests use node:test, which is incompatible with vitest (pending migration)
        "**/testConnectionMessage.test.ts",
        // Tauri modules require @tauri-apps/api which only exists in desktop builds
        "**/src/tauri/**",
      ],
      coverage: {
        provider: "v8",
        reporter: ["text", "html", "json", "json-summary", "lcov", "cobertura"],
        include: ["src/**/*.{ts,tsx}"],
        exclude: [
          "src/test/**",
          "src/tauri/**",
          "src/**/*.d.ts",
          "src/main.tsx",
          "src/vite-env.d.ts",
        ],
        thresholds: {
          statements: 5,
          branches: 4,
          functions: 3,
          lines: 5,
        },
      },
    },
    optimizeDeps: {
      include: ["diff"],
      esbuildOptions: {
        plugins: [chatScrollPolicyOptimizer, chatSubmitGuardOptimizer],
      },
    },
    build: {
      ...(desktop ? { outDir: "dist-tauri" } : {}),
      // Output to QwenPaw's console directory,
      // so we don't need to copy files manually after build.
      // outDir: path.resolve(__dirname, "../src/qwenpaw/console"),
      // emptyOutDir: true,
      cssCodeSplit: true,
      manifest: !desktop,
      sourcemap: mode !== "production" && !desktop,
      chunkSizeWarningLimit: 1000,
      rollupOptions: {
        ...(desktop ? { input: path.resolve(__dirname, "tauri.html") } : {}),
        output: {
          onlyExplicitManualChunks: true,
          manualChunks(id) {
            // Automatic splitting keeps the small desktop shell independent
            // of the console's UI vendor bundle.
            if (desktop) return;
            // Keep shared icons together to avoid a burst of tiny HTTP/2
            // requests when Console is served through Platform Relay.
            if (id.includes("node_modules/lucide-react/")) {
              return "icons-vendor";
            }
            // A shared runtime must not land in a lazy consumer that its
            // vendor imports back (for example Monaco and TabbedEditor).
            if (
              id.includes("commonjsHelpers.js") ||
              id.includes("vite/preload-helper")
            ) {
              return "runtime-vendor";
            }
            // Share D3 between lazy charts and maps without hoisting it into UI.
            if (
              id.includes("node_modules/d3-") ||
              id.includes("node_modules/d3/")
            ) {
              return "d3-vendor";
            }
            // Sharing the providers and the history snapshot lets lazy chat
            // components read the same state across ConsoleApp URLs.
            if (
              id.endsWith("/src/contexts/AuthStatusContext.tsx") ||
              id.endsWith("/src/contexts/ApprovalContext.tsx") ||
              id.endsWith("/src/pages/Chat/historyMessageWindowStore.ts")
            ) {
              return "console-context";
            }
            // React core
            if (
              id.includes("node_modules/react/") ||
              id.includes("node_modules/react-dom/") ||
              // v7 defines the router context in react-router, not the DOM re-export.
              id.includes("node_modules/react-router/") ||
              id.includes("node_modules/react-router-dom/") ||
              id.includes("node_modules/scheduler/")
            ) {
              return "react-vendor";
            }
            if (
              id.includes("node_modules/@ant-design/plots/") ||
              id.includes("node_modules/@antv/")
            ) {
              return "charts-vendor";
            }
            if (
              id.includes("node_modules/monaco-editor/") ||
              id.includes("node_modules/@monaco-editor/") ||
              id.includes("node_modules/state-local/")
            ) {
              return "editor-vendor";
            }
            // The selector reads the SDK's context via a module-private Symbol.
            // Keep both in one chunk even when a host rewrites import URLs.
            if (id.includes("node_modules/use-context-selector/")) {
              return "chat-vendor";
            }
            // Keep the chat package's internally circular modules together,
            // but leave its other dependencies in the lazy import graph.
            const chatPackageRoot = "node_modules/@agentscope-ai/chat/";
            const chatPackageIndex = id.indexOf(chatPackageRoot);
            if (chatPackageIndex >= 0) {
              const chatRelativePath = id.slice(
                chatPackageIndex + chatPackageRoot.length,
              );
              if (!chatRelativePath.includes("node_modules/")) {
                return "chat-vendor";
              }
            }
            // Let Rollup split UI exports by actual use. Merging every antd
            // export here would pull deferred plugin components and icons
            // back into the entry.
            // i18n
            if (
              id.includes("node_modules/i18next/") ||
              id.includes("node_modules/react-i18next/")
            ) {
              return "i18n-vendor";
            }
            // Markdown rendering
            if (
              id.includes("node_modules/react-markdown/") ||
              id.includes("node_modules/remark-gfm/") ||
              id.includes("node_modules/rehype") ||
              id.includes("node_modules/remark") ||
              id.includes("node_modules/unified/") ||
              id.includes("node_modules/mdast") ||
              id.includes("node_modules/hast") ||
              id.includes("node_modules/micromark")
            ) {
              return "markdown-vendor";
            }
            // Drag and drop
            if (id.includes("node_modules/@dnd-kit/")) {
              return "dnd-vendor";
            }
          },
        },
      },
    },
  };
});
