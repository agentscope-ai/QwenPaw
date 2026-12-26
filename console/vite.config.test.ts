import { execFileSync } from "node:child_process";
import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

function loadDeploymentConfig(
  basename: string | undefined,
  mode = "production",
  apiBaseUrl = "/backend",
) {
  const env: NodeJS.ProcessEnv = {
    ...process.env,
    BASE_URL: "https://unrelated.example.com",
    VITE_API_BASE_URL: apiBaseUrl,
  };
  delete env.VITE_CONSOLE_BASENAME;
  if (basename !== undefined) env.VITE_CONSOLE_BASENAME = basename;

  // Load build tooling in Node, outside jsdom's browser globals.
  const output = execFileSync(
    process.execPath,
    [
      "--input-type=module",
      "--eval",
      `import { loadConfigFromFile } from "vite";
       const { config } = await loadConfigFromFile({
         command: "build", mode: ${JSON.stringify(mode)},
       });
       const document = config.plugins.find(p => p.name === "console-host-document");
       const { manualChunks } = config.build.rollupOptions.output;
       process.stdout.write(JSON.stringify({
         base: config.base ?? "/",
         html: document.transformIndexHtml(
           '<head><base href="/" /><meta name="qwenpaw-base-path" content="" /></head>',
         ),
         apiBase: config.define.VITE_API_BASE_URL,
         contextChunks: [
           "./src/contexts/AuthStatusContext.tsx",
           "./src/contexts/ApprovalContext.tsx",
         ].map(id => manualChunks(import.meta.resolve(id))),
         historyChunk: manualChunks(
           import.meta.resolve("./src/pages/Chat/historyMessageWindowStore.ts")
         ),
         routerChunks: ["react-router-dom", "react-router"].map(id =>
           manualChunks(import.meta.resolve(id))
         ),
         chatChunks: [
           "@agentscope-ai/chat/lib/AgentScopeRuntimeWebUI/core/Context/ChatAnywhereMessagesContext.js",
           "use-context-selector",
         ].map(id => manualChunks(import.meta.resolve(id))),
         assetBaseOverride: config.define["import.meta.env.BASE_URL"],
         assetUrlOverride: Boolean(config.experimental?.renderBuiltUrl),
       }));`,
    ],
    {
      env,
      encoding: "utf8",
    },
  );
  return JSON.parse(output) as {
    base: string;
    html: string;
    apiBase: string;
    chatChunks: string[];
    routerChunks: string[];
    contextChunks: string[];
    historyChunk?: string;
    assetBaseOverride?: string;
    assetUrlOverride: boolean;
  };
}

describe("console deployment configuration", () => {
  it("bundles the chat message context and its selector together", () => {
    const { chatChunks } = loadDeploymentConfig(undefined);
    expect(chatChunks).toEqual(["chat-vendor", "chat-vendor"]);
  });

  it("keeps the router context outside the lazy ConsoleApp chunk", () => {
    const { routerChunks } = loadDeploymentConfig(undefined);
    expect(routerChunks).toEqual(["react-vendor", "react-vendor"]);
  });

  it("keeps chat providers shared across ConsoleApp URLs", () => {
    const { contextChunks } = loadDeploymentConfig(undefined);
    expect(contextChunks).toEqual(["console-context", "console-context"]);
  });

  it("shares the history snapshot between Chat and its lazy window", () => {
    const { historyChunk } = loadDeploymentConfig(undefined);
    expect(historyChunk).toBe("console-context");
  });

  it.each([undefined, "", " "])(
    "uses Vite's standard relative asset handling when the basename is %j",
    (basename) => {
      const config = loadDeploymentConfig(basename);
      expect(config.base).toBe("./");
      expect(config.html).toContain('<base href="/" />');
      expect(config.html).toContain(
        '<meta name="qwenpaw-console-protocol" content="1">',
      );
      expect(config.html.match(/<base /g)).toHaveLength(1);
      expect(config.assetUrlOverride).toBe(false);
      expect(config.assetBaseOverride).toBeUndefined();
    },
  );

  it("includes the runtime base-path meta marker", () => {
    const html = readFileSync("index.html", "utf8");
    expect(html).toContain('<base href="/" />');
    expect(html).toContain('<meta name="qwenpaw-base-path" content="" />');
    expect(html).not.toContain("window.__qpBase");
  });

  it.each([
    ["/qwenpaw", "/qwenpaw/"],
    ["/qwenpaw/", "/qwenpaw/"],
    ["qwenpaw", "/qwenpaw/"],
    [" /apps/qwenpaw// ", "/apps/qwenpaw/"],
    ["/", "/"],
  ])("uses %j as the asset prefix %j", (basename, base) => {
    const config = loadDeploymentConfig(basename);
    expect(config.base).toBe(base);
    expect(config.html).toContain(
      base === "/" ? '<base href="/" />' : `<base href="${base}">`,
    );
    expect(config.html).toContain(
      '<meta name="qwenpaw-console-protocol" content="1">',
    );
    expect(config.html.match(/<base /g)).toHaveLength(1);
    expect(config.apiBase).toBe('"/backend"');
    expect(config.assetUrlOverride).toBe(false);
    expect(config.assetBaseOverride).toBeUndefined();
  });

  it("keeps the API at /api when a custom build basename has no API base", () => {
    const config = loadDeploymentConfig("/custom", "production", "");
    expect(config.base).toBe("/custom/");
    expect(config.apiBase).toBe('""');
  });

  it("keeps the Tauri asset base at the root regardless of the web basename", () => {
    const config = loadDeploymentConfig("/qwenpaw", "tauri");
    expect(config.base).toBe("/");
    expect(config.apiBase).toBe('""');
    expect(config.assetUrlOverride).toBe(false);
    expect(config.assetBaseOverride).toBeUndefined();
  });
});
