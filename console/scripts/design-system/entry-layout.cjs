// Run in layout.cjs's read-only browser. Each pair uses the same fixture.
const assert = require("node:assert/strict");
const pairs = [
  ["/imports", "/settings/import", "main > section[aria-label]"],
  ["/backups", "/settings/backups", "input[placeholder]"],
  ["/voice-transcription", "/settings/voice", '[data-voice-field="mode"]'],
  ["/environments", "/settings/environments", "button[data-add]"],
];
const paths = pairs.flatMap(([direct, settings]) => [direct, settings]);

const fixtures = {
  "/backups": [],
  "/backups/jobs/active": null,
  "/envs": [],
  "/envs/catalog": [],
  "/workspace/audio-mode": { audio_mode: "auto" },
  "/workspace/transcription-provider-type": {
    transcription_provider_type: "local",
  },
  "/workspace/transcription-model": { transcription_model: "demo" },
  "/workspace/transcription-providers": {
    providers: [],
    configured_provider_id: "",
  },
  "/workspace/local-whisper-status": {
    enabled: false,
    installed: false,
    available: false,
  },
  "/agents/default/portability/imports/sources": [],
  "/agents/default/portability/imports/jobs/current": null,
};
async function check(page, host, data) {
  Object.assign(data, fixtures);
  for (const [direct, settings, target] of pairs) {
    const samples = new Map();
    for (const path of [direct, settings]) {
      for (const width of [1440, 1920, 2560, 390]) {
        await page.setViewportSize({
          width,
          height: width === 390 ? 844 : 900,
        });
        await page.goto(host + path);
        const root = page.locator(
          path === direct ? ".page-content" : "main[data-core-settings]",
        );
        await root.locator(target).first().waitFor();
        assert.equal(new URL(page.url()).pathname, path);
        const headings = await page
          .getByRole("heading", { level: 1 })
          .allTextContents();
        const visibleTitle = await root
          .locator('[class*="breadcrumbCurrent"]')
          .first()
          .innerText();
        assert.deepEqual(
          headings.map((value) => value.trim()),
          [visibleTitle.trim()],
          path,
        );
        const s = await root.evaluate(async (el, selector) => {
          await document.fonts.ready;
          await new Promise((done) =>
            requestAnimationFrame(() => requestAnimationFrame(done)),
          );
          const header = el.querySelector("[data-page-header]");
          const title = header.querySelector('[class*="breadcrumbCurrent"]');
          const anchor = el.querySelector(selector);
          const mode = el.querySelector('[data-voice-field="mode"]');
          const description = mode?.querySelector(
            '[role="radiogroup"] + [aria-live]',
          );
          const group = mode?.querySelector("h2");
          const bounds = el.getBoundingClientRect();
          const box = title.getBoundingClientRect();
          const body = anchor.getBoundingClientRect();
          return {
            available: bounds.width,
            left: box.left - bounds.left,
            top: box.top - bounds.top,
            size: parseFloat(getComputedStyle(title).fontSize),
            weight: getComputedStyle(title).fontWeight,
            height: header.offsetHeight,
            divider: getComputedStyle(header).borderBottomWidth,
            background: getComputedStyle(header).backgroundColor,
            blur: getComputedStyle(header).backdropFilter,
            gap: body.left - box.left,
            body: body.width,
            controlHeight: body.height,
            group: group && getComputedStyle(group).fontSize,
            description: description && getComputedStyle(description).fontSize,
            icon: anchor.querySelector("svg")?.getBoundingClientRect().width,
            overflow: el.scrollWidth - el.clientWidth,
          };
        }, target);
        const key = path + " " + width + " " + JSON.stringify(s);
        const small = width === 390;
        assert.equal(s.divider, "0px", key);
        assert.equal(s.background, "rgba(0, 0, 0, 0)", key);
        assert.equal(s.blur, "none", key);
        assert.equal(s.size, small ? 18 : 22, key);
        assert.equal(s.weight, "600", key);
        if (direct === "/environments") {
          assert.equal(s.icon, 16, key);
          assert.equal(s.controlHeight, small ? 44 : 36, key);
        }
        if (direct === "/voice-transcription") {
          assert.equal(s.group, "16px", key);
          assert.equal(s.description, "12px", key);
        }
        if (small && direct !== "/environments")
          assert.equal(s.height, 68, key);
        assert.ok(s.overflow <= 1 && s.left >= (small ? 15 : 23), key);
        if (!small) assert.equal(s.height, 76, key);
        if (direct === "/imports" || direct === "/voice-transcription")
          assert.ok(Math.abs(s.gap) <= 1, key);
        const prev = samples.get(width);
        if (prev && Math.abs(prev.available - s.available) <= 1) {
          for (const prop of ["left", "top", "height", "body"])
            assert.ok(
              Math.abs(prev[prop] - s[prop]) <= 1,
              key + " vs " + JSON.stringify(prev),
            );
        } else if (prev) {
          assert.ok(small && Math.abs(prev.left - s.left) <= 1, key);
        }
        samples.set(width, s);
      }
    }
    console.log("entry layout PASS", direct, settings);
  }
}
module.exports = { paths, check, fixtures };
