// Run inside layout.cjs's deny-by-default browser context.
const assert = require("node:assert/strict");
const paths = [
  "/tools",
  "/skills",
  "/skill-pool",
  "/settings/agent-config",
  "/settings/debug",
  "/heartbeat",
  "/settings/heartbeat",
];
const samples = ["docx", "pdf", "xlsx"].map((name, i) => ({
  name,
  description: "Sample",
  source: "builtin",
  enabled: i !== 1,
  path: "fixture",
  content: "Example",
  tags: [],
  sync_status: "synced",
}));
const fixtures = {
  "/config/heartbeat": {
    enabled: false,
    every: "417m",
    target: "main",
    timeoutSeconds: 300,
    activeHours: { start: "22:15", end: "07:30" },
  },
  "/skills": samples,
  "/skills/pool": samples,
  "/skills/workspaces": [],
  "/skills/pool/builtin-notice": {},
  "/tools": ["read_file", "write_file"].map((name, i) => ({
    name,
    enabled: i === 0,
    description: "",
    icon: "",
    async_execution: false,
  })),
  "/console/debug/backend-logs": {
    content: "INFO sample",
    exists: true,
    lines: 1,
    path: "sample.log",
  },
  "/workspace/running-config": {
    loop: { iteration: { max_iterations: 100 } },
    reme_light_memory_config: {
      needs_reindex: false,
      embedding_model_config: {},
    },
  },
};

async function check(p, host, data) {
  await p.setViewportSize({ width: 1440, height: 900 });
  const original = { ...data };
  Object.assign(data, fixtures);
  try {
    for (const [mode, accent] of [
      ["light"],
      ["dark"],
      ["light", "#5eead4"],
      ["dark", "#5eead4"],
      ["light"],
    ]) {
      data["/config/theme"] = accent ? { accent } : {};
      await p.evaluate(
        (theme) => localStorage.setItem("qwenpaw-theme", theme),
        mode,
      );
      for (const path of paths) {
        const where = [path, mode, accent || "brand"].join(" ");
        await p.goto(host + path, { timeout: 60000 });
        const pool = path === "/skill-pool";
        const toggle = p.locator("button[role=switch]:visible:not(:disabled)");
        const views = p.locator(
          'button[aria-pressed][aria-label="卡片视图"],button[aria-pressed][aria-label="列表视图"]',
        );
        await (pool ? views : toggle).first().waitFor({ timeout: 15000 });
        await p.mouse.move(1, 1);
        await p.waitForFunction(
          ({ mode, accent }) =>
            document.documentElement.classList.contains("dark-mode") ===
              (mode === "dark") &&
            getComputedStyle(document.documentElement)
              .getPropertyValue("--app-accent")
              .trim()
              .toLowerCase() ===
              (accent || (mode === "dark" ? "#ff9d4d" : "#ff7f16")),
          { mode, accent },
        );
        // Read after the theme and initial selection transitions have settled.
        await p.waitForTimeout(500);
        if (!pool) {
          const tracks = await toggle.evaluateAll((els) =>
            els.map((e) => {
              const css = getComputedStyle(e);
              const handle = e.querySelector('[class*="switch-handle"]');
              return {
                on: e.ariaChecked,
                bg: css.backgroundColor,
                thumb:
                  handle &&
                  getComputedStyle(handle, "::before").backgroundColor,
              };
            }),
          );
          assert.ok(tracks.length, where);
          if (path !== "/settings/debug")
            assert.equal(new Set(tracks.map((x) => x.on)).size, 2, where);
          for (const { on, bg, thumb } of tracks) {
            assert.ok(["true", "false"].includes(on), where);
            assert.equal(
              thumb,
              mode === "dark" ? "rgb(21, 21, 22)" : "rgb(255, 255, 255)",
              where,
            );
            if (on === "false")
              assert.equal(
                bg,
                mode === "dark" ? "rgb(142, 142, 148)" : "rgb(133, 132, 130)",
                where,
              );
            else if (accent)
              assert.equal(
                bg,
                mode === "dark" ? "rgb(94, 234, 212)" : "rgb(52, 129, 117)",
                where,
              );
            else
              assert.equal(
                bg,
                mode === "dark" ? "rgb(255, 157, 77)" : "rgb(204, 90, 5)",
                where,
              );
          }
          const inspect = async () => {
            for (const state of ["true", "false"]) {
              const el = p
                .locator(
                  'button[role=switch][aria-checked="' +
                    state +
                    '"]:visible:not(:disabled)',
                )
                .first();
              if (!(await el.count())) continue;
              const shot = await el.screenshot({ animations: "disabled" });
              const ratio = await p.evaluate(async (bytes) => {
                const img = new Image();
                img.src = "data:image/png;base64," + bytes;
                await img.decode();
                const c = document.createElement("canvas").getContext("2d");
                c.drawImage(img, 0, 0);
                function lum(x) {
                  const rgb = c.getImageData(
                    Math.floor(x),
                    Math.floor(img.height / 2),
                    1,
                    1,
                  ).data;
                  return [0.2126, 0.7152, 0.0722].reduce((s, k, i) => {
                    const v = rgb[i] / 255;
                    return (
                      s +
                      k *
                        (v <= 0.04045
                          ? v / 12.92
                          : ((v + 0.055) / 1.055) ** 2.4)
                    );
                  }, 0);
                }
                const a = lum(img.height / 2),
                  b = lum(img.width - img.height / 2);
                return (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05);
              }, shot.toString("base64"));
              console.log("contrast", where, state, ratio.toFixed(2));
              assert.ok(
                ratio >= 3,
                where + " thumb/track " + state + " " + ratio,
              );
            }
          };
          await inspect();
          if (path === "/tools") {
            await toggle.first().focus();
            await p.keyboard.press("Shift+Tab");
            await p.keyboard.press("Tab");
            assert.ok(
              await toggle
                .first()
                .evaluate(
                  (e) =>
                    e.matches(":focus-visible") &&
                    getComputedStyle(e).outlineStyle === "solid",
                ),
              where + " focus",
            );
            if (accent && mode === "light") {
              const style = await p.addStyleTag({
                content: "button[role=switch]{background:white!important}",
              });
              try {
                await assert.rejects(inspect, /thumb\/track/);
              } finally {
                await style.evaluate((e) => e.remove());
              }
              await p.waitForTimeout(450);
              await inspect();
            }
          }
          if (path === "/settings/agent-config") {
            const field = p
              .locator(
                ".qwenpaw-select-borderless .qwenpaw-select-selector,.ant-select-borderless .ant-select-selector",
              )
              .first();
            assert.ok(
              await field.evaluate((e) => {
                const c = getComputedStyle(e);
                return (
                  c.backgroundColor === "rgba(0, 0, 0, 0)" &&
                  (c.borderTopWidth === "0px" ||
                    c.borderTopColor === "rgba(0, 0, 0, 0)")
                );
              }),
              where + " borderless",
            );
          }
        }
        if (path === "/tools" || path === "/skills" || pool) {
          assert.equal(await views.count(), 2, where);
          for (let i = 0; i < 2; i++) {
            await views.nth(i).click();
            assert.equal(
              await views.nth(i).getAttribute("aria-pressed"),
              "true",
              where + " selected view",
            );
            await p.mouse.move(1, 1);
            await p.waitForTimeout(350);
            const chosen = await views.evaluateAll((els) =>
              els
                .filter((e) => e.ariaPressed === "true")
                .map((e) => {
                  const css = getComputedStyle(e),
                    probe = document.createElement("span");
                  probe.style.color = "var(--app-control-ink)";
                  e.append(probe);
                  const correct = css.color === getComputedStyle(probe).color;
                  probe.remove();
                  return [correct, css.backgroundColor];
                }),
            );
            assert.deepEqual(
              chosen,
              [
                [
                  true,
                  mode === "dark" ? "rgb(31, 31, 31)" : "rgb(255, 255, 255)",
                ],
              ],
              where + " view " + i,
            );
          }
        }
        if (path === "/skills" || pool) {
          const pick = p
            .locator("button[role=checkbox][data-skill-trigger]")
            .first();
          await pick.click();
          await p
            .locator("button[data-skill-trigger][aria-checked=true]")
            .first()
            .waitFor({ timeout: 5000 });
          const checked = await pick
            .locator("span + span")
            .first()
            .evaluate((e) => [
              getComputedStyle(e).backgroundColor,
              getComputedStyle(e).color,
            ]);
          assert.notEqual(checked[0], checked[1], where + " checked glyph");
          await pick.click();
        }
        console.log("state PASS", where);
      }
    }
  } finally {
    for (const key of Object.keys(fixtures)) delete data[key];
    Object.assign(data, original);
  }
}
module.exports = { paths, check, fixtures };
