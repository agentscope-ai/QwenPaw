const assert = require("node:assert/strict");
const pairs = [
  ["settings", "general", "通用", "外观与语言"],
  ["cron-jobs", "cron-jobs", "定时任务", "晨间简报"],
  ["channels", "channels", "频道", "待审批"],
  ["heartbeat", "heartbeat", "心跳", "心跳指令"],
  ["skills", "agent-skills", "技能", "docx"],
  ["tools", "tools", "工具", "读取文件"],
  ["mcp", "mcp", "MCP", "Demo MCP"],
  ["acp", "acp", "ACP", "qwen_code"],
  ["imports", "import", "导入", "选择应用"],
  ["agent-config", "agent-config", "运行配置", "基础设置"],
  ["market", "marketplace", "扩展", "Studio"],
  ["agents", "agents", "智能体管理", "Atlas"],
  ["models", "models", "模型", "全局默认模型"],
  ["skill-pool", "skill-pool", "技能池", "docx"],
  ["environments", "environments", "环境变量", "自定义变量"],
  ["community-settings", "community", "社区与消息", "尚未连接"],
  ["security", "security", "安全", "工具防护"],
  ["offload-policy", "offload-policy", "工具后台策略", "保持前台执行"],
  ["token-usage", "token-usage", "Token 消耗", "趋势"],
  ["backups", "backups", "备份", "创建备份"],
  ["debug", "debug", "调试", "INFO sample"],
  ["voice-transcription", "voice", "语音转写", "音频模式"],
];
const paths = pairs.flatMap(([direct, key]) => [
  "/" + direct,
  "/settings/" + key,
]);
async function seed(p, data) {
  const { fixtures } = require("./states.cjs");
  const app = {
    id: "studio",
    name: "Studio",
    description: "Sample",
    version: "1.0",
    author: "Demo",
    category: "tools",
    status: "active",
    settings: [],
    permissions: {},
    backends: {},
  };
  Object.assign(data, require("./entry-layout.cjs").fixtures, fixtures, {
    "/workspace/running-config": data["/workspace/running-config"],
    "/skills/refresh": fixtures["/skills"],
    "/skills/pool/builtin-sources": [],
    "/settings/offload-policy": { default_action: "offload" },
    "/agents/backends": [],
    "/agent-stats/llm-tool-trend": [],
    "/token-usage/details": [],
    "/console/inbox/events": { events: [], total: 0, unread_count: 0 },
    "/community/connection": { connected: false },
    "/community/report/resources": [],
    "/config/security/tool-guard": {
      enabled: true,
      guarded_tools: [],
      denied_tools: [],
      disabled_rules: [],
      custom_rules: [],
      auto_denied_rules: [],
      shell_evasion_checks: {},
    },
    "/config/security/tool-guard/builtin-rules": [],
    "/config/security/sandbox": {
      enabled: false,
      effective: false,
      active: false,
    },
    "/config/security/sandbox/deny-paths-protection": {
      enabled: false,
      protected_paths: [],
    },
    "/models": [
      {
        id: "provider",
        name: "Sample Provider",
        models: [],
        extra_models: [],
        is_custom: false,
        is_local: false,
        require_api_key: true,
        api_key: "",
        base_url: "",
        generate_kwargs: {},
        chat_model: "OpenAIChatModel",
      },
    ],
    "/pawapps": { total: 1, apps: [app] },
    "/plugins": [{ ...app, enabled: true, loaded: true }],
    "/mcp-plugin": {
      id: "qwenpaw-mcp",
      status: "active",
      enabled: true,
      installed: true,
      available: true,
      diagnostics: [],
    },
    "/mcp": [
      {
        key: "demo",
        name: "Demo MCP",
        transport: "stdio",
        enabled: false,
        command: "demo",
        args: [],
        env: {},
      },
    ],
    "/mcp/access-principals": [],
    "/frontend_plugin": [
      {
        id: "qwenpaw-mcp",
        frontend_entry: "index.js",
        enabled: true,
        status: "active",
      },
    ],
  });
  await p.route(
    /^http:\/\/(localhost|127\.0\.0\.1):\d+\/api\/frontend_plugin\/qwenpaw-mcp\/files\/index\.js(\?.*)?$/,
    (r) =>
      r.request().method() !== "GET"
        ? r.abort()
        : r.fulfill({
            path: require("node:path").resolve(
              __dirname,
              "../../../plugins/protocol/mcp/frontend/dist/index.js",
            ),
            contentType: "application/javascript",
          }),
  );
  await p.route(
    /^http:\/\/(localhost|127\.0\.0\.1):\d+\/api\/qwenpaw-mcp\/management\?/,
    (r) =>
      r.request().method() !== "GET"
        ? r.abort()
        : r.fulfill({
            json: {
              workspace_id: new URL(r.request().url()).searchParams.get(
                "agent_id",
              ),
              plugin_id: "qwenpaw-mcp",
            },
          }),
  );
}

const widths = [1440, 390, 1920, 2560];
const frame = (path) =>
  path.startsWith("/settings") ? "main[data-core-settings]" : ".page-content";
// Only settle finite layout transitions. Live status animations may run forever.
async function settle(p) {
  await p.evaluate(async () => {
    await document.fonts.ready;
    const frame = () => new Promise((r) => requestAnimationFrame(r));
    await frame();
    await frame();
    await Promise.allSettled(
      document
        .getAnimations()
        .filter(
          (a) =>
            a instanceof CSSTransition && a.effect.getTiming().duration <= 1000,
        )
        .map((a) => a.finished),
    );
    await frame();
    // The side rail also animates through JS. Compare only after geometry settles.
    const root =
      document.querySelector("main[data-core-settings]") ||
      document.querySelector(".page-content");
    let previous,
      since = performance.now(),
      deadline = since + 3500;
    while (performance.now() < deadline) {
      const b = root.getBoundingClientRect();
      const next = [b.x, b.width, root.clientWidth].join(",");
      if (next !== previous) {
        previous = next;
        since = performance.now();
      }
      if (performance.now() - since > 160) return;
      await frame();
    }
    throw Error("host is still moving");
  });
}
// These compact settings pages deliberately use the page picker as their
// visible title. Keep measuring the content inset inside main, not the picker.
const pickerTitle = (path, width) =>
  width === 390 && ["/settings/cron-jobs", "/settings/security"].includes(path);
const pickerLabel =
  '[class*="mobileNavigation"] > [aria-label="设置"] [class$="-select-selection-item"]';

async function snap(p, path, key, title, marker, width) {
  const root = p.locator(frame(path)).first();
  await root
    .getByText(marker, { exact: false })
    .first()
    .waitFor({ state: "visible", timeout: 12000 });
  await settle(p);
  const headings = await p.getByRole("heading", { level: 1 }).allTextContents();
  assert.deepEqual(
    headings.map((x) => x.trim()),
    [title],
    path + " H1",
  );
  assert.equal(new URL(p.url()).pathname, path);
  const picker = pickerTitle(path, width);
  const box = await root.evaluate(
    (r, label) => {
      const heading =
        r.querySelector('[class*="breadcrumbCurrent"]') ||
        r.querySelector('[class*="__pageTitle__"] h2');
      const t = label ? r.parentElement.querySelector(label) : heading;
      if (!t) return null;
      const content = label
        ? r.querySelector("[data-page-header]").parentElement
        : t;
      const b = t.getBoundingClientRect(),
        a = r.getBoundingClientRect();
      return {
        title: t.innerText.trim(),
        width: a.width,
        x: content.getBoundingClientRect().x - a.x,
        y: b.y - a.y,
        font: getComputedStyle(t).fontSize,
        over: Math.max(
          document.documentElement.scrollWidth - innerWidth,
          r.scrollWidth - r.clientWidth,
        ),
        visible:
          b.width > 0 &&
          b.height > 0 &&
          b.left >= 0 &&
          b.right <= innerWidth &&
          (!label ||
            (b.top >= 0 &&
              b.bottom <= innerHeight &&
              t.checkVisibility({
                opacityProperty: true,
                visibilityProperty: true,
              }) &&
              t.scrollWidth <= t.clientWidth &&
              !heading?.getClientRects().length)),
      };
    },
    picker ? pickerLabel : null,
  );
  assert(box, path + " title missing");
  assert(box.over <= 1, path + " overflow " + JSON.stringify(box));
  assert.equal(await p.evaluate(() => innerWidth), width);
  assert(box.visible, path + " title hidden");
  assert.equal(
    box.title,
    { acp: "ACP 协议接入", mcp: "MCP 客户端" }[key] || title,
    path + " title",
  );
  assert.equal(
    box.font,
    picker ? "14px" : width === 390 ? "18px" : "22px",
    path + " font",
  );
  return box;
}
async function controls(p, path, key, width) {
  const root = p.locator(frame(path)).first();
  const input = root
    .locator(
      key === "skill-pool"
        ? 'input[placeholder="按名称筛选"]:visible'
        : 'input[placeholder^="搜索"]:visible',
    )
    .last();
  const read = () =>
    input.evaluate((e) => {
      const host = e.parentElement;
      const svg = host.querySelector("svg");
      return [
        host.offsetHeight,
        svg?.getBoundingClientRect().width,
        parseFloat(getComputedStyle(svg).strokeWidth),
        e.getAttribute("aria-label")?.trim().length > 0,
      ];
    });
  const coarse = await p.evaluate(
    () => matchMedia("(pointer: coarse)").matches,
  );
  assert.equal(coarse, width === 390, "pointer mode");
  const expected = [coarse ? 44 : key === "market" ? 36 : 40, 16, 2, true];
  assert.deepEqual(await read(), expected, path + " search " + width);
  if (["tools", "skills", "skill-pool"].includes(key)) {
    const buttons = root.locator(
      'button[aria-pressed][aria-label="卡片视图"],button[aria-pressed][aria-label="列表视图"]',
    );
    assert.equal(await buttons.count(), 2);
    assert.equal(
      await buttons.evaluateAll(
        (xs) => xs.filter((x) => x.ariaPressed === "true").length,
      ),
      1,
    );
    assert.equal(
      await buttons.filter({ visible: true }).count(),
      width === 390 ? 1 : 2,
      path + " visible view controls " + width,
    );
  }
  if (path === "/market" && width === 1440) {
    await input.fill("Stu");
    await settle(p);
    assert.deepEqual(await read(), expected, "filled search");
    await input.fill("");
  }
}
async function check(p, host, data) {
  await seed(p, data);
  p.setDefaultTimeout(12000);
  if (process.argv.includes("--cards-only"))
    return require("./card-states.cjs").check(p, host, data, pairs);
  const cdp = await p.context().newCDPSession(p);
  const issues = [];
  assert.equal(new Set(paths).size, 44);
  assert.equal(pairs.length, 22);

  let checked = 0;
  for (let [i, [key, , title, marker]] of pairs.entries()) {
    const samples = new Map();
    for (let path of paths.slice(i * 2, i * 2 + 2)) {
      try {
        await p.setViewportSize({ width: 1440, height: 900 });
        await p.goto(host + path, {
          waitUntil: "domcontentloaded",
          timeout: 60000,
        });
        for (let width of widths) {
          await cdp.send("Emulation.setTouchEmulationEnabled", {
            enabled: width === 390,
          });
          await p.setViewportSize({ width, height: width === 390 ? 844 : 900 });
          const read = () => snap(p, path, key, title, marker, width);
          const box = await read();
          if (pickerTitle(path, width)) {
            const hidden = await p.addStyleTag({
              content: `${pickerLabel} { display: none !important; }`,
            });
            try {
              await assert.rejects(read, /title hidden/);
            } finally {
              await hidden.evaluate((el) => el.remove());
            }
            await read();
            console.log(
              "mutation PASS",
              path,
              width,
              "reject hidden picker title",
            );
          }
          const prev = samples.get(width);
          if (prev) {
            // The compact direct entry reserves the 56px rail. Compare the content inset.
            if (width === 390 && key !== "settings") {
              assert(
                Math.abs(prev.width - 334) <= 1 &&
                  Math.abs(box.width - 390) <= 1,
                path + " rail " + JSON.stringify([prev, box]),
              );
            }
            for (const prop of width === 390 && key !== "settings"
              ? ["x"]
              : ["x", "y", "width"])
              assert(
                Math.abs(prev[prop] - box[prop]) <= 1,
                path +
                  " " +
                  width +
                  " " +
                  prop +
                  " " +
                  JSON.stringify([prev, box]),
              );
          } else samples.set(width, box);
          if (["tools", "skills", "skill-pool", "market"].includes(key))
            await controls(p, path, key, width);
          if (key === "skill-pool" && (width === 390 || width === 1440)) {
            if (width === 390) {
              const destination = p.locator(
                'button[aria-pressed][aria-label$="视图"]:visible',
              );
              const label = await destination.getAttribute("aria-label");
              assert.match(label, /^(卡片|列表)视图$/);
              await destination.focus();
              for (const keyName of ["Enter", "Space"]) {
                await p.keyboard.press(keyName);
                await controls(p, path, key, width);
                assert.equal(
                  await destination.getAttribute("aria-pressed"),
                  "false",
                );
                assert.equal(
                  (await destination.getAttribute("aria-label")) === label,
                  keyName === "Space",
                );
                assert(
                  await destination.evaluate(
                    (e) => document.activeElement === e,
                  ),
                );
              }
              const duplicate = await p.addStyleTag({
                content:
                  'button[aria-label$="视图"][aria-pressed="true"]{display:flex!important}',
              });
              try {
                await assert.rejects(
                  () => controls(p, path, key, width),
                  /visible view controls/,
                );
              } finally {
                await duplicate.evaluate((e) => e.remove());
              }
              await controls(p, path, key, width);
            }
            const wrong = width === 390 ? 40 : 44;
            const style = await p.addStyleTag({
              content: `div:has(>input[placeholder="按名称筛选"]){height:${wrong}px!important}`,
            });
            try {
              await assert.rejects(
                () => controls(p, path, key, width),
                /search/,
              );
            } finally {
              await style.evaluate((element) => element.remove());
            }
            await controls(p, path, key, width);
            console.log("mutation PASS", path, width, "reject", wrong);
          }
          if (path === "/tools" && width === 1440) {
            const duplicate = await p.evaluateHandle(() =>
              document.body.appendChild(
                Object.assign(document.createElement("h1"), {
                  textContent: "工具",
                }),
              ),
            );
            try {
              await assert.rejects(read, /H1/);
            } finally {
              await duplicate.evaluate((e) => e.remove());
            }
            const css = await p.addStyleTag({
              content:
                'input[placeholder="搜索工具"]{height:68px!important} div:has(>input[placeholder="搜索工具"]){height:70px!important}',
            });
            try {
              await assert.rejects(
                () => controls(p, path, key, width),
                /search/,
              );
            } finally {
              await css.evaluate((e) => e.remove());
            }
            await read();
            await controls(p, path, key, width);
            console.log("mutation PASS heading and search");
          }
          checked++;
        }
        console.log("matrix PASS", path, widths.join("/"));
      } catch (e) {
        console.error("matrix FAIL", path, e.message.slice(0, 450));
        issues.push(path);
      }
    }
  }
  assert.deepEqual(issues, []);
  assert.equal(checked, 176);
  console.log("matrix total", checked);
}
module.exports = { paths, check };
