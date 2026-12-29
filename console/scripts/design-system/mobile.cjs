// Runs only in layout.cjs's isolated browser context.
const assert = require("node:assert/strict");
const keys = ["ALIBABA_CLOUD_ACCESS_KEY_ID", "QWENPAW_SHELL_MEMORY_LIMIT_MB"];
const skill = "multi_agent_collaboration";
const labels = {
  "/tools": "工具",
  "/environments": "环境变量",
  "/offload-policy": "工具后台策略",
  "/market": "扩展",
  "/inbox": "收件箱",
};
const paths = Object.keys(labels);
const fixtures = {
  "/settings/offload-policy": { default_action: "offload" },
  "/envs": keys.map((key) => ({ key, value: "sample" })),
  "/envs/catalog": [],
  "/market/providers": [
    {
      key: "qwenpaw",
      label: "QwenPaw",
      available: true,
      supports_browse: true,
    },
  ],
  "/market/categories": [],
  "/mail-access-control/processing-pauses": [],
  "/console/inbox/events": { events: [], total: 0, unread_count: 0 },
};

async function check(p, host, data) {
  Object.assign(data, fixtures);
  const search = (route) =>
    route.fulfill({
      json: {
        results: [
          {
            id: 1,
            name: skill,
            source: "qwenpaw",
            source_label: "QwenPaw",
            slug: "demo/sample",
            description: "Example",
            version: "1.0",
            author: "Example",
            stats: {},
            icon_url: null,
          },
        ],
        errors: [],
        by_provider: { qwenpaw: { has_more: false, total: 1 } },
      },
    });
  const endpoint =
    /^https?:\/\/(localhost|127\.0\.0\.1)(:\d+)?\/api\/market\/search(\?.*)?$/;
  await p.route(endpoint, search);
  try {
    for (const [width, mode, accent, pin] of [
      [390, "light"],
      [320, "dark"],
      [430, "light", "#5eead4", true],
    ]) {
      await p.setViewportSize({ width, height: width === 320 ? 568 : 844 });
      data["/config/theme"] = accent ? { accent } : {};
      await p.evaluate(
        ({ mode, pin }) => {
          localStorage.setItem("qwenpaw-theme", mode);
          if (pin)
            localStorage.setItem(
              "qwenpaw_sidebar_focus_items_v1",
              JSON.stringify([
                "core.tools",
                "core.environments",
                "core.offload-policy",
                "core.marketplace",
              ]),
            );
          else localStorage.removeItem("qwenpaw_sidebar_focus_items_v1");
        },
        { mode, pin },
      );
      for (const path of paths) {
        const label = width + " " + path;
        await p.goto(host + path + (path === "/market" ? "?tab=skills" : ""));
        const rail = p.locator("aside [aria-current]:visible");
        await rail.first().waitFor({ timeout: 10000 });
        await p.mouse.move(width - 2, 1);
        await p.waitForTimeout(450);
        assert.equal(await rail.count(), 1, label);
        const owner = !pin && path !== "/market" && path !== "/inbox";
        assert.equal(
          await rail.getAttribute("aria-current"),
          owner ? "location" : "page",
          label,
        );
        assert.equal(
          await rail.getAttribute("aria-label"),
          owner ? "设置" : labels[path],
          label,
        );
        const state = await rail.evaluate((el) => {
          const rect = el.getBoundingClientRect();
          const bounds = el
            .closest('[class*="__collapsedNavScroll"]')
            ?.getBoundingClientRect();
          const probe = document.createElement("span");
          probe.style.cssText =
            "position:absolute;color:var(--app-nav-selected-text);background:var(--app-nav-selected-bg)";
          el.append(probe);
          const actual = getComputedStyle(el),
            expected = getComputedStyle(probe);
          const result = {
            visible:
              rect.top >= (bounds?.top ?? 0) - 1 &&
              rect.bottom <= (bounds?.bottom ?? innerHeight) + 1,
            ink: actual.color === expected.color,
            fill:
              actual.backgroundColor === expected.backgroundColor &&
              actual.backgroundColor !== "rgba(0, 0, 0, 0)",
            theme: document.documentElement.classList.contains("dark-mode"),
            accent: getComputedStyle(document.documentElement)
              .getPropertyValue("--app-accent")
              .trim(),
          };
          probe.remove();
          return result;
        });
        assert.equal(state.theme, mode === "dark", label);
        if (accent) assert.equal(state.accent.toLowerCase(), accent, label);
        assert.ok(
          state.visible && state.ink && state.fill,
          label + " " + JSON.stringify(state),
        );
        if (owner) {
          assert.equal(
            await rail.getAttribute("aria-haspopup"),
            "dialog",
            label,
          );
          await rail.click();
          const dialog = p.getByRole("dialog").first();
          await dialog.waitFor({ timeout: 4000 });
          await dialog.focus();
          await p.keyboard.press("Escape");
          await dialog.waitFor({ state: "hidden", timeout: 4000 });
          assert.ok(
            await rail.evaluate((el) => document.activeElement === el),
            label + " focus",
          );
        }
        if (path === "/environments") {
          const key = p.locator("main code").filter({ hasText: keys[1] });
          await key.first().waitFor({ timeout: 5000 });
          assert.ok(
            await key
              .first()
              .evaluate(
                (e) =>
                  e.offsetHeight <=
                  parseFloat(getComputedStyle(e).lineHeight) * 2,
              ),
            label + " key height",
          );
          if (width === 320) {
            await key.first().press("Enter");
            assert.equal(
              await key.first().getAttribute("aria-expanded"),
              "true",
            );
            assert.ok(
              await key
                .first()
                .evaluate((e) => e.scrollWidth <= e.clientWidth + 1),
              label + " full key",
            );
            await key.first().press("Escape");
            assert.ok(
              await key.first().evaluate((e) => e === document.activeElement),
              label + " key focus",
            );
            assert.equal(
              await key.first().getAttribute("aria-expanded"),
              "false",
            );
          }
        }
        if (path === "/market") {
          const name = p
            .locator("main button")
            .filter({ hasText: skill })
            .first();
          await name.waitFor({ timeout: 5000 });
          const ends = await name.evaluate((el) => {
            const lines = {};
            const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
            const range = document.createRange();
            while (walker.nextNode()) {
              const node = walker.currentNode;
              for (let i = 0; i < node.length; i++) {
                range.setStart(node, i);
                range.setEnd(node, i + 1);
                const y = range.getBoundingClientRect().top;
                lines[y] = (lines[y] || "") + node.data[i];
              }
            }
            return Object.values(lines);
          });
          assert.equal(ends.join(""), skill);
          assert.ok(
            ends.length <= 2 &&
              ends.slice(0, -1).every((line) => line.endsWith("_")),
            label + " " + ends,
          );
        }
        console.log("mobile PASS", label);
      }
    }
  } finally {
    await p.unroute(endpoint, search);
  }
}
module.exports = { paths, check };
