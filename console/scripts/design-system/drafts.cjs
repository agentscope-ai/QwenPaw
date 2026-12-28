// Runs only inside layout.cjs after the synthetic request guard has passed.
const assert = require("node:assert/strict");
const { mkdirSync } = require("node:fs");
const { join } = require("node:path");

module.exports = async function drafts(page, host) {
  const output = process.env.DS_SNAPSHOTS;
  if (output) mkdirSync(output);
  for (const [width, height, theme] of [
    [1440, 900, "light"],
    [390, 844, "dark"],
  ]) {
    await page.setViewportSize({ width, height });
    await page.evaluate(
      (value) => localStorage.setItem("qwenpaw-theme", value),
      theme,
    );
    for (const path of ["/market", "/settings/marketplace"]) {
      for (const [query, label] of [
        ["drafts=1", "草稿箱"],
        ["compose=question", "发帖"],
        ["compose=discussion", "发帖"],
      ]) {
        await page.goto(host + path + "?tab=community&" + query, {
          waitUntil: "domcontentloaded",
        });
        const title = page.getByRole("heading", { name: label, exact: true });
        await title.waitFor({ timeout: 15000 });
        await page.evaluate(() => document.fonts.ready);
        const h1 = page.getByRole("heading", { level: 1 });
        const check = async () => {
          assert.equal(await h1.count(), 1, "unique page heading");
          assert.equal(await title.evaluate((e) => e.tagName), "H2");
        };
        await check();
        assert.equal(
          await page.evaluate(
            () => document.documentElement.scrollWidth - innerWidth,
          ),
          0,
        );
        assert.equal(
          await page.evaluate(() =>
            document.documentElement.classList.contains("dark-mode"),
          ),
          theme === "dark",
        );
        const link = page
          .locator('a[href="/settings/community"]:visible')
          .last();
        await link.click({ trial: true, timeout: 5000 });
        const area = title.locator("xpath=../..");
        if (output)
          await area.screenshot({
            animations: "disabled",
            path: join(
              output,
              (path === "/market" ? "direct" : "settings") +
                "-" +
                width +
                (query === "drafts=1" ? "" : "-" + query.slice(8)) +
                ".png",
            ),
          });
        const extra = await area.evaluateHandle((n) =>
          n.appendChild(
            Object.assign(document.createElement("h1"), {
              textContent: "duplicate",
            }),
          ),
        );
        try {
          await assert.rejects(check, /unique page heading/);
        } finally {
          await extra.evaluate((n) => n.remove());
          await extra.dispose();
        }
        await check();
        console.log(
          "drafts PASS",
          query,
          path,
          width,
          theme,
          "duplicate rejected and removed",
        );
      }
    }
  }
};
