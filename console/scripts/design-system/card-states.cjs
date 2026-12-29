const assert = require("node:assert/strict");
const targets = {
  channels: [
    ['button[class*="__channelCard__"]'],
    ['button[class*="__availableItem__"]'],
  ],
  skills: [['[class*="__skillSurface__"] .qwenpaw-card']],
  "skill-pool": [['[class*="PoolSkillCard-module__card__"]']],
  tools: [
    [
      '[data-settings-target="tool:read_file"]',
      'button[class*="__toolDetailTrigger__"]',
    ],
  ],
  acp: [
    [
      '[class*="ServiceCard-module__compact__"]',
      'button[class*="__configure__"]',
    ],
  ],
  mcp: [
    [
      '[class*="ServiceCard-module__compact__"]',
      'button[class*="__configure__"]',
    ],
  ],
  models: [['button[class*="Directory-module__tile__"]']],
  market: [[".qwenpaw-card"]],
};
async function outline(card) {
  return card.evaluate((el) => {
    const swatch = document.createElement("span");
    swatch.style.color = "var(--app-accent-border)";
    el.append(swatch);
    const expected = getComputedStyle(swatch).color;
    swatch.remove();
    const css = getComputedStyle(el);
    const borders = ["top", "right", "bottom", "left"].map((side) => {
      const prop = "border-" + side + "-";
      return (
        parseFloat(css.getPropertyValue(prop + "width")) > 0 &&
        css.getPropertyValue(prop + "color") === expected
      );
    });
    return [el.matches(":hover"), borders.every(Boolean), css.cursor];
  });
}
async function measure(card, handle) {
  await handle.hover();
  await card.evaluate(async (el) => {
    await Promise.all(
      el
        .getAnimations()
        .filter((a) => a.effect.getTiming().iterations !== Infinity)
        .map((a) => a.finished),
    );
  });
  const [hover, paint] = await outline(card);
  assert(hover, "pointer missed surface");
  assert(paint, "theme border");
  assert.equal(
    await handle.evaluate((e) => getComputedStyle(e).cursor),
    "pointer",
    "action cursor",
  );
}
async function check(p, host, data, pairs) {
  await p.setViewportSize({ width: 1440, height: 900 });
  const issues = [];
  for (const [mode, accent] of [["light"], ["dark"], ["light", "#286ce0"]]) {
    data["/config/theme"] = accent ? { accent } : {};
    await p.evaluate(
      (mode) => localStorage.setItem("qwenpaw-theme", mode),
      mode,
    );
    for (const [key, alias] of pairs) {
      if (!targets[key]) continue;
      for (const path of ["/" + key, "/settings/" + alias]) {
        try {
          await p.mouse.move(1, 1);
          await p.goto(host + path, {
            waitUntil: "domcontentloaded",
            timeout: 60000,
          });
          const root = p
            .locator(
              path.startsWith("/settings/")
                ? "main[data-core-settings]"
                : ".page-content",
            )
            .first();
          await p.waitForFunction(
            (expected) =>
              getComputedStyle(document.documentElement)
                .getPropertyValue("--app-accent")
                .trim()
                .toLowerCase() === expected,
            accent || (mode === "dark" ? "#ff9d4d" : "#ff7f16"),
            { timeout: 8000 },
          );
          for (const [sel, child] of targets[key]) {
            const card = root.locator(sel).first();
            await card.waitFor({ timeout: 8500 });
            const handle = child ? card.locator(child).first() : card;
            await measure(card, handle);
            if (path === "/channels" && !accent && mode === "light" && !child) {
              const prior = await card.getAttribute("style");
              try {
                await card.evaluate((e) =>
                  e.style.setProperty(
                    "border-right-color",
                    "black",
                    "important",
                  ),
                );
                await assert.rejects(
                  () => measure(card, handle),
                  /theme border/,
                );
                await card.evaluate((e) => {
                  e.style.removeProperty("border-right-color");
                  e.style.setProperty("cursor", "default", "important");
                });
                await assert.rejects(
                  () => measure(card, handle),
                  /action cursor/,
                );
              } finally {
                await card.evaluate(
                  (e, s) =>
                    s === null
                      ? e.removeAttribute("style")
                      : e.setAttribute("style", s),
                  prior,
                );
              }
              await measure(card, handle);
              console.log("mutation PASS", sel);
            }
          }
          if (key === "market") {
            await root.getByText("插件", { exact: true }).first().click();
            const passive = root
              .locator('article[aria-label="Studio"]')
              .first();
            await passive.hover({ timeout: 8000 });
            await passive.evaluate((el) =>
              Promise.allSettled(
                el
                  .getAnimations()
                  .filter((a) => a.effect.getTiming().iterations !== Infinity)
                  .map((a) => a.finished),
              ),
            );
            const [hover, valid, cursor] = await outline(passive);
            assert(hover && valid, "passive outline");
            assert.notEqual(cursor, "pointer", "passive body");
            await passive.locator("button").first().focus();
            assert(
              await passive.evaluate((el) =>
                el.contains(document.activeElement),
              ),
            );
          }
          console.log("hover PASS", path, accent || mode);
        } catch (e) {
          console.log("HOVER FAIL", path, e.message.slice(0, 230));
          issues.push(path);
        }
      }
    }
  }
  assert.deepEqual(issues, []);
}
module.exports = { check };
