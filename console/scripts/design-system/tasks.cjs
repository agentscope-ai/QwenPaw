// Real application, synthetic data. The caller owns the network allowlist.
const assert = require("node:assert/strict");
const paths = [
  "/heartbeat",
  "/settings/heartbeat",
  "/cron-jobs",
  "/settings/cron-jobs",
];
const fixtures = {
  "/config/heartbeat": {
    enabled: true,
    every: "6h",
    target: "main",
    timeoutSeconds: 300,
    activeHours: { start: "22:15", end: "07:30" },
  },
  "/workspace/files/HEARTBEAT.md": { content: "检查待办事项" },
  "/cron/dispatch-targets": { items: [], channels: ["console"] },
  "/cron/jobs": [
    {
      id: "sample",
      name: "晨间简报",
      enabled: true,
      meta: {},
      schedule: { type: "cron", timezone: "Asia/Shanghai", cron: "0 9 * * *" },
      task_type: "text",
      text: "检查待办",
      dispatch: {
        channel: "console",
        type: "channel",
        target: { user_id: "demo", session_id: "demo" },
        mode: "final",
      },
      runtime: {
        max_concurrency: 1,
        timeout_seconds: 120,
        misfire_grace_seconds: 60,
      },
    },
  ],
};
function measure(hb) {
  const visible = (s) =>
    [...document.querySelectorAll(s)].filter((x) => x.clientWidth > 0);
  const field = hb ? "heartbeatPage" : "toolbar";
  const frame = visible('[class*="__' + field + '__"]')[0];
  const list = hb
    ? frame
    : visible('[class*="__mobileCardList__"],[class*="__tableCard__"]')[0];
  if (!frame || !list) return null;
  const elements = [
    document.documentElement,
    frame,
    list,
    ...visible(
      '[class*="table-content"],[class*="table-body"],[class*="__presets__"]',
    ),
  ];
  const rect = frame.getBoundingClientRect();
  return {
    left: Math.round(rect.left),
    width: Math.round(rect.width),
    list: list.clientWidth,
    overflow: Math.max(...elements.map((e) => e.scrollWidth - e.clientWidth)),
  };
}
async function check(page, host) {
  const failures = [],
    wide = new Map();
  for (const path of paths) {
    const hb = path.endsWith("heartbeat");
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.goto(host + path);
    const trigger = hb
      ? page.locator('textarea[aria-label="HEARTBEAT.md"]')
      : page.getByText("晨间简报", { exact: true }).first();
    await trigger.waitFor({ timeout: 15000 });
    await page.evaluate(() => document.fonts.ready);
    for (const width of [2560, 1920, 1024, 769, 768, 767, 375, 1440]) {
      await page.setViewportSize({
        width,
        height: width >= 1920 ? (width * 9) / 16 : 900,
      });
      let sample = null;
      await page.waitForTimeout(250);
      for (let attempt = 0; attempt < 15; attempt++) {
        const current = await page.evaluate(measure, hb);
        if (current && JSON.stringify(current) === JSON.stringify(sample))
          break;
        sample = current;
        await page.waitForTimeout(120);
        if (attempt === 14)
          throw Error("Unstable layout " + path + " " + width);
      }
      console.log(JSON.stringify({ path, width, sample }));
      if (
        sample.overflow > 1 ||
        sample.width > (hb ? 1041 : 1201) ||
        !(await trigger.isVisible())
      )
        failures.push(
          path + " " + width + " content overflow or missing target",
        );
      if (width >= 1440) {
        const id = path.split("/").pop() + width;
        const prev = wide.get(id);
        if (
          prev &&
          Math.abs(
            prev.left + prev.width / 2 - sample.left - sample.width / 2,
          ) > 2
        )
          failures.push(path + " " + width + " center mismatch");
        if (prev && Math.abs(prev.width - sample.width) > 1)
          failures.push(path + " " + width + " dual-entry width mismatch");
        wide.set(id, sample);
      }
    }
    if (!hb) {
      await trigger.click();
      // The editor now mounts the wheel inside the time popover.
      await page
        .getByRole("button", { name: "执行时间", exact: true })
        .click({ timeout: 6000 });
      await page.getByRole("dialog", { name: "执行时间" }).waitFor();
    }
    const current = page.locator('[class*="__duration__"]').first();
    await current.waitFor({ timeout: 5000 });
    const compact = await current.evaluate(
      (e) =>
        e.hasAttribute("data-compact") &&
        !!e.querySelector("[data-current]") &&
        parseFloat(
          getComputedStyle(e.querySelector("[data-current]")).fontSize,
        ) <= 36,
    );
    if (!compact) failures.push(path + " oversized time control");
    if (!hb) {
      await page.keyboard.press("Escape");
      await current.waitFor({ state: "hidden" });
      await page.keyboard.press("Escape");
    }
  }
  assert.deepEqual(
    failures,
    [],
    "Task layout regressions: " + failures.join(", "),
  );
}
module.exports = { paths, fixtures, check };
