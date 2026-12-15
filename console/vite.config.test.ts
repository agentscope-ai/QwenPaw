import { execFileSync } from "node:child_process";
import { describe, expect, it } from "vitest";

function loadDeploymentConfig(basename: string | undefined) {
  const env: NodeJS.ProcessEnv = {
    ...process.env,
    BASE_URL: "https://unrelated.example.com",
    VITE_API_BASE_URL: "/backend",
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
         command: "build", mode: "production",
       });
       const document = config.plugins.find(p => p.name === "console-host-document");
       const { manualChunks } = config.build.rollupOptions.output;
       process.stdout.write(JSON.stringify({
         base: config.base ?? "/",
         html: document.transformIndexHtml("<head></head>"),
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
    "keeps assets at the root when the basename is %j",
    (basename) => {
      const config = loadDeploymentConfig(basename);
      expect(config.base).toBe("./");
      expect(config.html).toContain('<base href="/">');
    },
  );

  it.each([
    ["/qwenpaw", "/qwenpaw/"],
    ["/qwenpaw/", "/qwenpaw/"],
    ["qwenpaw", "/qwenpaw/"],
    [" /apps/qwenpaw// ", "/apps/qwenpaw/"],
    ["/", "/"],
  ])("uses %j as the asset prefix %j", (basename, base) => {
    const config = loadDeploymentConfig(basename);
    expect(config.base).toBe(base);
    expect(config.html).toContain(`<base href="${base}">`);
    expect(config.apiBase).toBe('"/backend"');
  });
});
