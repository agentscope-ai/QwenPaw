// Reuse layout.cjs's isolated context. Compare usable space, not viewport x.
const assert = require("node:assert/strict");
const paths = ["/agent-config", "/settings/agent-config"];

async function check(p, host) {
  for (const width of [390, 1440, 1920, 2560]) {
    await p.setViewportSize({
      width,
      height: width === 390 ? 844 : Math.round((width * 9) / 16),
    });
    let reference;
    for (const path of paths) {
      await p.goto(host + path);
      const tab = p.locator('[data-settings-tab="workspace"]:visible').first();
      await tab.waitFor({ timeout: 30000 });
      await p.getByRole("heading", { name: "基础设置", exact: true }).waitFor();
      await p
        .locator(
          '[data-settings-target="modelSelector.enableFallback"]:visible',
        )
        .waitFor();
      await p.evaluate(() => document.fonts.ready);
      const sample = await tab.evaluate((el) => {
        const root = el.closest("[data-settings-frame]");
        const host = root.closest("main[data-core-settings]") || root;
        const bounds = host.getBoundingClientRect();
        const title = root.querySelector(
          '[data-page-header] [class*="breadcrumbCurrent"]',
        );
        const header = title.closest("[data-page-header]");
        const group = root.querySelector("h2");
        const hint = group.nextElementSibling.querySelector("small");
        const toggle = root
          .querySelector(
            '[data-settings-target="modelSelector.enableFallback"]',
          )
          .parentElement.querySelector("[role=switch]");
        const rect = group.getBoundingClientRect();
        const sw = toggle.getBoundingClientRect();
        // Measure before scrolling, then test both edges on the button itself.
        const sample = {
          left: rect.left - bounds.left,
          right: bounds.right - rect.right,
          available: bounds.width,
          edges: [title, el].map(
            (n) => n.getBoundingClientRect().left - rect.left,
          ),
          frame: [rect.left, rect.width],
          fonts: [title, group, hint].map((n) => getComputedStyle(n).fontSize),
          header: header.offsetHeight,
          toggle: [sw.width, sw.height],
          overflow: root.scrollWidth - root.clientWidth,
        };
        toggle.scrollIntoView({ block: "center", behavior: "instant" });
        const { x, y, width, height } = toggle.getBoundingClientRect();
        const owns = (dx, dy) =>
          toggle.contains(
            document.elementFromPoint(x + width / 2 + dx, y + height / 2 + dy),
          );
        const hit = [-1, 1].every(
          (side) =>
            owns(0, side * 21) && owns(side * 21, 0) && !owns(0, side * 23),
        );
        return { ...sample, hit };
      });
      const compact = width === 390;
      const inset = Math.max(compact ? 16 : 24, (sample.available - 1200) / 2);
      const label = path + " " + width;
      for (const x of [sample.left, sample.right])
        assert.ok(Math.abs(x - inset) <= 1, label + " gutter " + x);
      assert.ok(
        sample.edges.every((x) => Math.abs(x) <= 1),
        label + " title/tab alignment",
      );
      assert.deepEqual(
        sample.fonts,
        [compact ? "18px" : "22px", "16px", "12px"],
        label,
      );
      assert.deepEqual(sample.toggle, [44, 24], label);
      assert.ok(sample.hit, label + " switch target");
      assert.ok(
        compact ? sample.header >= 68 : sample.header === 76,
        label + " header",
      );
      assert.ok(sample.overflow <= 1, label + " overflow");
      if (reference && !compact)
        assert.ok(
          sample.frame.every((x, i) => Math.abs(x - reference[i]) <= 1),
          label + " dual entry",
        );
      await p.locator('[data-settings-tab="memory"]:visible').first().click();
      const memory = p.locator("[data-settings-frame]").last();
      const dimension = memory.locator(
        '[id$="embedding_model_config_dimensions"]:visible',
      );
      await dimension.waitFor({ timeout: 10000 });
      // Compare the painted switch and the entire stepper, not their form cells.
      const geometry = await dimension.evaluate((input) => {
        const frame = input.closest("[data-settings-frame]");
        const model = frame.querySelector(
          '[id$="embedding_model_config_model_name"]',
        );
        const toggle = frame.querySelector(
          '[id$="embedding_model_config_use_dimensions"]',
        );
        const numeric = (suffix) =>
          frame
            .querySelector('[id$="' + suffix + '"]')
            .closest('[class*="stepper"]');
        const step = input.closest('[class*="stepper"]');
        const rect = (node) => node.getBoundingClientRect();
        return {
          ordered: rect(step).bottom <= rect(toggle).top,
          right: [
            step,
            toggle,
            numeric("auto_fin_window_hours"),
            numeric("auto_memory_search_config_max_results"),
          ].map((node) => rect(node).right - rect(model).right),
          overflow: frame.scrollWidth - frame.clientWidth,
        };
      });
      assert.ok(
        geometry.ordered && geometry.overflow <= 1,
        label + JSON.stringify(geometry),
      );
      assert.ok(
        geometry.right.every((x) => Math.abs(x) <= 1),
        label + JSON.stringify(geometry),
      );
      reference = sample.frame;
      console.log("runtime PASS", label, sample.frame);
    }
  }
}
module.exports = { paths, check };
