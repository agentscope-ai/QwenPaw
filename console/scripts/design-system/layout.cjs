// Vite development server only. All API responses are synthetic.
const { chromium } = require(process.env.DS_PLAYWRIGHT || "playwright");
const assert = require("node:assert/strict");
const host = process.env.DS_ORIGIN || "http://localhost:5175";
assert.match(host, /^http:\/\/(localhost|127\.0\.0\.1):\d+$/);
const entries = require("./entry-layout.cjs");
const runtime = require("./runtime-layout.cjs");
const states = require("./states.cjs");
const mobile = require("./mobile.cjs");
const tasks = require("./tasks.cjs");
const matrix = require("./matrix.cjs");
const routes = [
  "/settings/acp",
  "/acp",
  "/settings/channels",
  "/channels",
  "/settings/general",
  "/settings",
];
async function run() {
  const browser = await chromium.launch({ channel: process.env.DS_CHANNEL });
  try {
    const c = await browser.newContext({
      serviceWorkers: "block",
      locale: "zh-CN",
    });
    const agent = {
      id: "default",
      name: "Atlas",
      workspace_dir: "/fixture/atlas",
      enabled: true,
      backend: "qwenpaw",
    };
    const cfg = {
      light_context_config: { strategy: "scroll" },
      reme_light_memory_config: {
        auto_fin_cron_enabled: true,
        embedding_model_config: {
          backend: "openai",
          model_name: "demo",
          dimensions: 1024,
          use_dimensions: true,
        },
      },
      loop: { iteration: { max_iterations: 100 } },
    };
    const data = {
      "/auth/status": { enabled: false },
      "/agents": { agents: [agent] },
      "/agents/default": agent,
      "/workspace/language": { language: "zh" },
      "/workspace/running-config": cfg,
      "/workspace/project-directory": {
        path: agent.workspace_dir,
        name: "Atlas",
        is_workspace_default: true,
        workspace_dir: agent.workspace_dir,
        exists: true,
      },
      "/workspace/project-directory/dirs": {
        project_dirs: [],
        source: "workspace_fallback",
        workspace_dir: agent.workspace_dir,
      },
      "/config/user-timezone": { timezone: "Asia/Shanghai" },
      "/config/theme": {},
      "/models/active": { effective_max_input_length: 65536 },
      "/coding-mode": { enabled: false },
      "/version": {},
      "/settings/upload-limit": {},
      "/remote-access/platform": {},
      "/__probe": { ok: 1 },
    };
    for (let k of [
      "chats",
      "chats/groups",
      "models",
      "plugins",
      "frontend_plugin",
      "console/push-messages",
      "profile/avatars",
      "tools",
      "tools/config",
      "agents/memory/backends",
      "config/channels/schemas",
      "workspace/project-directory/list",
    ])
      data["/" + k] = [];
    await c.addInitScript(() => localStorage.setItem("language", "zh"));
    await c.routeWebSocket(/.*/, (w) => w.close());
    let ready = false;
    await c.route("**/*", (r) => {
      let q = r.request(),
        u = new URL(q.url()),
        p = u.pathname;
      if (
        p.startsWith("/api/") &&
        q.method() === "GET" &&
        ["localhost", "127.0.0.1"].includes(u.hostname) &&
        Object.hasOwn(data, p.slice(4))
      )
        return r.fulfill({
          // Use a literal JSON null for APIs with no current job.
          body: JSON.stringify(data[p.slice(4)]),
          contentType: "application/json",
          headers: {
            "Access-Control-Allow-Origin": host,
            "Access-Control-Allow-Credentials": "true",
          },
        });
      if (u.origin !== host || q.method() !== "GET") return r.abort();
      if (p === "/_probe")
        return r.fulfill({ contentType: "text/html", body: "<html></html>" });
      if (
        ready &&
        (/^\/(src|@vite|@id|node_modules|assets|fonts|locales)\//.test(p) ||
          p === "/public/online.svg" ||
          routes.includes(p) ||
          matrix.paths.includes(p) ||
          entries.paths.includes(p) ||
          runtime.paths.includes(p) ||
          tasks.paths.includes(p) ||
          mobile.paths.includes(p) ||
          states.paths.includes(p) ||
          /^\/(@react-refresh|[\w-]+\.(png|ico|svg))$/.test(p))
      )
        return r.continue();
      return r.abort();
    });
    let p = await c.newPage();
    await p.goto(host + "/_probe");
    let results = await p.evaluate(async () =>
      Promise.all(
        [
          "/api/__probe",
          "/api/_unknown",
          "/api/__probe",
          "https://example.invalid",
          "/src/ConsoleApp.tsx",
        ].map((x, i) =>
          fetch(x, i === 2 ? { method: "POST" } : {})
            .then((r) => r.json())
            .catch(() => false),
        ),
      ),
    );
    assert.deepEqual(results, [{ ok: 1 }, false, false, false, false]);
    console.log("interception PASS");
    ready = true;

    let names = [
      "dingtalk",
      "telegram",
      "discord",
      "feishu",
      "slack",
      "wecom",
      "qq",
      "whatsapp",
      "matrix",
      "studio",
    ];
    data["/config/channels/types"] = names;
    data["/config/channels/schemas"] = {};
    data["/config/channels"] = Object.fromEntries(
      names.map((n, i) => [
        n,
        {
          enabled: i < 3 || i === 9,
          isBuiltin: i !== 9,
          bot_prefix: i === 0 ? "@Atlas" : "",
        },
      ]),
    );
    data["/config/acp"] = {
      agents: Object.fromEntries(
        [
          "codex",
          "opencode",
          "qwen_code",
          "claude_code",
          "studio",
          "atlas-lab",
        ].map((k, i) => [
          k,
          {
            name: k,
            enabled: i % 2 === 0,
            command: i === 0 ? "codex" : "npx",
            args: ["-y", k + "-acp"],
            env: {},
          },
        ]),
      ),
    };
    data["/access-control/pending/all"] = [];
    Object.assign(data, tasks.fixtures);
    const errors = [];
    p.on("pageerror", (e) => errors.push(e.message));
    if (process.argv.includes("--drafts-only")) {
      data["/community/connection"] = { connected: false };
      data["/community/report/resources"] = [];
      await require("./drafts.cjs")(p, host);
      assert.deepEqual(errors, []);
      return;
    }
    if (
      process.argv.includes("--matrix-only") ||
      process.argv.includes("--cards-only")
    ) {
      await matrix.check(p, host, data);
      assert.deepEqual(errors, []);
      return;
    }
    if (process.argv.includes("--entries-only")) {
      await entries.check(p, host, data);
      assert.deepEqual(errors, []);
      return;
    }
    if (process.argv.includes("--mobile-only")) {
      await mobile.check(p, host, data);
      assert.deepEqual(errors, []);
      return;
    }
    if (process.argv.includes("--states-only")) {
      await states.check(p, host, data);
      await mobile.check(p, host, data);
      assert.deepEqual(errors, []);
      return;
    }
    if (!process.argv.includes("--tasks-only")) {
      await runtime.check(p, host);
      assert.deepEqual(errors, []);
      if (process.argv.includes("--runtime-only")) return;
    }
    if (!process.argv.includes("--tasks-only"))
      for (const width of [1920, 2560]) {
        await p.setViewportSize({ width, height: (width * 9) / 16 });
        let paired;
        for (const path of routes) {
          const general = path === "/settings" || path.endsWith("general");
          const frame = general ? "settingsCard" : "collectionControls";
          await p.goto(host + path);
          await p
            .locator('[class*="__' + frame + '__"]')
            .first()
            .waitFor({ timeout: 15000 });
          await p
            .getByText(
              general ? /主题/ : path.endsWith("acp") ? /codex/i : /钉钉/,
            )
            .first()
            .waitFor({ timeout: 10000 });
          await p.evaluate(() => document.fonts.ready);
          if (path.endsWith("/channels")) {
            for (const role of ["channelCard", "availableItem"]) {
              const card = p.locator(`button[class*="__${role}__"]`).first();
              await card.hover();
              const state = await card.evaluate(async (el) => {
                await Promise.all(el.getAnimations().map((a) => a.finished));
                const probe = document.createElement("span");
                probe.style.color = "var(--app-accent-border)";
                el.append(probe);
                const expected = getComputedStyle(probe).color;
                probe.remove();
                const style = getComputedStyle(el);
                return [style.cursor, style.borderColor, expected];
              });
              assert.deepEqual(
                state.slice(0, 2),
                ["pointer", state[2]],
                path + " " + role,
              );
            }
            await p.mouse.move(1, 1);
          }
          const measure = () =>
            p.evaluate((frame) => {
              const get = (s) =>
                document.querySelector('[class*="__' + s + '__"]');
              const body = get("channelsPage") || get("preferencePage");
              // Skip display:contents and the capped page wrapper when locating the host.
              let host = body.parentElement;
              while (host.parentElement && host.clientWidth <= body.clientWidth)
                host = host.parentElement;
              const target = get(frame);
              const box = (e) => {
                const r = e.getBoundingClientRect();
                return [r.left, r.width].map(Math.round);
              };
              const header =
                body.querySelector("[data-page-header]") || get("pageTitle");
              const group = get("channelsContainer") || target;
              const last = [
                ...target.querySelectorAll("button,input,[role=switch]"),
              ]
                .filter((e) => e.offsetWidth)
                .at(-1);
              const action = last.closest("[class*=__search__]") || last;
              return {
                host: box(host),
                frame: box(target),
                header: box(header),
                group: box(group),
                action: box(action),
                overflow: Math.max(
                  ...[document.documentElement, host, body, target].map(
                    (e) => e.scrollWidth - e.clientWidth,
                  ),
                ),
              };
            }, frame);
          let sample;
          async function settle() {
            for (let i = 0; i < 20; i++) {
              const next = await measure();
              if (JSON.stringify(sample) === JSON.stringify(next)) return;
              sample = next;
              await p.waitForTimeout(150);
            }
            throw Error("Layout did not settle");
          }
          await settle();
          const check = ({
            frame: [x, w],
            host: [left, available],
            action,
            header,
            group,
            overflow,
          }) => {
            assert.ok(
              w > 0 && w <= (general ? 1040 : 1200) + 1,
              "content width",
            );
            assert.ok(
              Math.abs(x + w / 2 - left - available / 2) <= 2,
              "host centering",
            );
            assert.ok(overflow <= 1, "horizontal overflow");
            for (const [start, size] of [header, group])
              assert.ok(
                size > 0 &&
                  size <= available + 1 &&
                  Math.abs(start + size / 2 - x - w / 2) <= 2,
                "section alignment",
              );
            assert.ok(
              action[0] >= x - 1 && action[0] + action[1] <= x + w + 1,
              "action outside frame",
            );
          };
          console.log(JSON.stringify({ path, width, ...sample }));
          check(sample);
          if (paired) {
            assert.ok(
              sample.frame.every((v, i) => Math.abs(v - paired[i]) <= 2),
              "entry alignment",
            );
            paired = null;
          } else paired = sample.frame;
          if (path === "/settings/acp" && width === 2560) {
            const style = await p.addStyleTag({
              content:
                '[class*="__collectionControls__"]{min-width:2174px!important}',
            });
            try {
              const overwide = await measure();
              assert.throws(() => check(overwide), /content width/);
            } finally {
              await style.evaluate((e) => e.remove());
            }
            check(await measure());
            console.log("2174px negative control rejected and restored");
          }
        }
      }
    if (!process.argv.includes("--tasks-only"))
      await entries.check(p, host, data);
    await tasks.check(p, host);
    if (!process.argv.includes("--tasks-only"))
      await states.check(p, host, data);
    if (!process.argv.includes("--tasks-only"))
      await mobile.check(p, host, data);
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
}
run().catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
