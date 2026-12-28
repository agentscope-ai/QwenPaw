import assert from "node:assert/strict";
import { inspect, added, reviewSummary } from "./rules.mjs";

export function registerRuleTests(test) {
  const page = "src/pages/Agent/ACP/index.tsx";
  const foreign = "../../Control/Channels/index.module.less";
  test("private styles resolve relative, alias, dynamic, re-export and query forms", async () => {
    for (const code of [
      `import '${foreign}'`,
      "import '@/pages/Control/Channels/index.module.less?inline'",
      `import('${foreign}')`,
      `export * from '${foreign}'`,
      `require('${foreign}')`,
    ]) {
      const [item] = await inspect(page, code);
      assert.equal(item.level, "error");
      assert.equal(
        item.key,
        "private-style src/pages/Control/Channels/index.module.less",
      );
    }
  });
  test("allow siblings within one page and shared components", async () => {
    assert.deepEqual(
      await inspect(
        page,
        "import './components/Row.module.less';import '@/components/interaction/SharedModal';",
      ),
      [],
    );
  });
  test("only match flat page styles at the same normalized stem", async () => {
    const file = "src/pages/Agent/Panel.tsx";
    for (const source of [
      "./Panel.module.less",
      "@/pages/Agent/Panel.module.css",
    ]) {
      assert.deepEqual(await inspect(file, `import '${source}'`), []);
    }
    for (const source of [
      "./Other.module.less",
      "./Nested/Panel.module.less",
      "@/pages/Control/Panel.module.less",
      "@/pages/Agent/Other.module.css?inline",
    ]) {
      const [item] = await inspect(file, `import '${source}'`);
      assert.equal(item.level, "error");
      assert.match(item.key, /^private-style /);
    }
  });
  test("no page logic in interaction primitives even with inline disable", async () => {
    const [item] = await inspect(
      "src/components/interaction/Foo.tsx",
      "/* eslint-disable */ import '@/pages/Agent/ACP'",
    );
    assert.equal(item.level, "error");
  });
  test("LESS imports and nested declarations, no comment or variable noise", async () => {
    const items = await inspect(
      "src/pages/Agent/ACP/main.less",
      `@import "${foreign}"; .a { /* gap: 1px */ color:var(--app-text); &:hover {padding: 0 4px; border-radius: 8px; color:#fff; box-shadow:0 0 1px black} }`,
    );
    assert.deepEqual(
      items.map((i) => i.key.split(" ")[0]),
      ["private-style", "spacing", "radius", "color", "shadow"],
    );
    assert.ok(items.slice(1).every((i) => i.level === "review"));
  });
  test("raw controls prompt review without rejecting domain controls", async () => {
    const items = await inspect(
      page,
      'const el=<><InputNumber/><input type="number"/><Modal/><NumberStepper/><SettingsDrawer/></>',
    );
    assert.deepEqual(
      items.map((i) => i.level),
      ["review", "review", "review"],
    );
  });
  test("moving a diagnostic does not hide a second occurrence or changed selector", async () => {
    const old = await inspect(page, `import '${foreign}'`);
    const current = await inspect(
      page,
      `\nimport '${foreign}'\nimport '${foreign}'`,
    );
    assert.deepEqual(added(old, current), [current[1]]);
    const sheet = "src/pages/Agent/ACP/main.less";
    assert.equal(
      added(
        await inspect(sheet, ".a{gap:5px}"),
        await inspect(sheet, ".b{gap:5px}"),
      ).length,
      1,
    );
  });
  test("parse failures cannot silently pass", async () => {
    assert.throws(() => inspect(page, "const x = <"));
    await assert.rejects(inspect("src/pages/X/index.less", ".a {"));
  });
  test("shared drawer aliases are safe and renamed vendor controls stay visible", async () => {
    const items = await inspect(
      page,
      "import {SettingsDrawer as Drawer} from '@/components/interaction/SettingsDrawer'; import {Modal as Dialog} from 'antd'; const el=<><Drawer/><Dialog/></>",
    );
    assert.deepEqual(
      items.map((i) => i.key),
      ["control Modal"],
    );
  });

  test("state colors belong to shared adapters, not page overrides", async () => {
    const file = "src/pages/Agent/Skills/index.module.less";
    for (const text of [
      '.page { [role="switch"] { &[aria-checked="true"] { background: var(--app-accent); } } }',
      ".row :global(.qwenpaw-switch-handle)::before {background-color: white}",
      '.views button[aria-pressed="true"] {color: var(--app-text)}',
      ".page {--app-switch-off:red;}",
    ])
      assert.ok(
        (await inspect(file, text)).some(
          (x) => x.level === "error" && x.key.startsWith("state-paint"),
        ),
        text,
      );
    for (const text of [
      '.page [role="switch"] {display:flex}',
      '.pick[role="checkbox"] {background:var(--app-fill)}',
      ".tabs button[aria-pressed=true] {color:var(--app-text)}",
    ])
      assert.deepEqual(await inspect(file, text), []);
    assert.deepEqual(
      await inspect(
        "src/styles/controlStates.less",
        ".ant-switch {background:var(--app-switch-on)}",
      ),
      [],
    );
  });

  test("container paint does not override a nested switch", async () => {
    const items = await inspect(
      "src/pages/Agent/Tools/index.module.less",
      '.row:has([role="switch"]) {background:var(--app-surface)} button:not([role="switch"]){background:none}',
    );
    assert.deepEqual(items, []);
  });

  test("shared styles have the same page boundary as scripts", async () => {
    for (const dir of [
      "interaction",
      "PageShell",
      "PageHeader",
      "InlineHelp",
    ]) {
      const file = "src/components/" + dir + "/X.less";
      const source = '@import (reference) "../../pages/Agent/Tools/X.less";';
      const before = await inspect(file, source);
      assert.deepEqual(
        before.map((x) => [x.level, x.key]),
        [["error", "primitive-page src/pages/Agent/Tools/X.less"]],
      );
      assert.equal(added(before, before).length, 0);
      assert.equal(
        added(before, await inspect(file, source + source)).length,
        1,
      );
      assert.equal(added(before, []).length, 0);
      for (const item of [
        '@import "@/pages/Agent/Tools/X.less";',
        '@import url("../../pages/Agent/Tools/X.css");',
        "@import url(../../pages/Agent/Tools/X.css);",
      ])
        assert.equal((await inspect(file, item))[0].level, "error");
      assert.deepEqual(
        await inspect(
          file,
          '@import "@/styles/tokens.css"; @import url("https://example.invalid/pages/a.css"); /* @import "@/pages/X"; */',
        ),
        [],
      );
    }
    assert.deepEqual(
      await inspect(
        "src/pages/Agent/Tools/X.less",
        '@import "@/components/interaction/X.less";',
      ),
      [],
    );
  });

  test("count actual icon exports, even within one import", async () => {
    const first = await inspect(
      page,
      'import {SearchOutlined as A} from "@ant-design/icons";',
    );
    assert.deepEqual(
      first.map((x) => [x.level, x.key]),
      [["error", "icon-source @ant-design/icons SearchOutlined"]],
    );
    const more = await inspect(
      page,
      'import {type IconProps, SearchOutlined as B, EditOutlined} from "@ant-design/icons";',
    );
    assert.deepEqual(
      added(first, more).map((x) => x.key),
      ["icon-source @ant-design/icons EditOutlined"],
    );
    assert.equal(added(more, first).length, 0);
    for (const line of [
      'import Icon from "@ant-design/icons/es/icons/SearchOutlined";',
      'export { EditOutlined as Edit } from "@ant-design/icons";',
      'export * from "@ant-design/icons";',
      'import("@ant-design/icons")',
      "import(`@ant-design/icons`)",
      "import(`@ant-design/icons/es/icons/CheckOutlined`)",
      "require(`@ant-design/icons`)",
      'require("@ant-design/icons")',
      'import * as Icons from "@ant-design/icons";',
    ])
      assert.equal((await inspect(page, line))[0].level, "error");
  });

  test("ordinary controls, types and similar package names are not icon imports", async () => {
    for (const line of [
      'import type {IconProps} from "@ant-design/icons";',
      'import {type IconProps} from "@ant-design/icons";',
      'export type {IconProps} from "@ant-design/icons";',
      'export {type IconProps} from "@ant-design/icons";',
      'import {Button} from "antd";',
      'import { Search } from "lucide-react";',
      "import(`@ant-design/${library}`)",
      "import(`lucide-react`)",
      "function setup(require: Function) { require(`@ant-design/icons`); }",
      'import A from "@ant-design/icons-extra";',
      'import Icon from "./Icon";',
      'function setup(require: Function) { require("@ant-design/icons"); }',
      '// import {EditOutlined} from "@ant-design/icons";',
    ])
      assert.deepEqual(await inspect(page, line), []);
    assert.deepEqual(
      await inspect(
        "src/components/Other/X.tsx",
        'import Icon from "@ant-design/icons";',
      ),
      [],
    );
  });

  test("only exact spacing defaults match, never offsets or private tokens", async () => {
    const items = await inspect(
      "src/pages/Agent/ACP/main.less",
      `
.a { padding: 0 var(--app-space-6, 24px) var(--app-space-4); }
.b { gap: var(--app-space-6, 25px); }
.c { margin: 2px var(--app-space-6, 24px); }
.d { gap: var(--app-space-7, 28px); }
.e { padding: var(--private, 24px); }
.f { margin-left: calc(var(--app-space-6, 24px) - 1px); }
.g { gap: 8px; }
.h { padding: var(--app-space-6, 24px) 1rem; }
.i { gap: calc(var(--app-space-6, 24px) * 2); }
`,
    );
    assert.equal(items.length, 9);
    assert.deepEqual(
      items.filter((i) => i.matchedFallback).map((i) => i.line),
      [2],
    );
    assert.ok(items.every((i) => i.level === "review"));
  });

  test("display grouping keeps duplicate locations, baseline counts and errors separate", async () => {
    const file = "src/pages/Agent/ACP/main.less";
    const before = await inspect(file, ".a {gap: 8px}");
    const after = await inspect(
      file,
      `@import "${foreign}"; .a{gap:8px}.b{gap:8px}
      .c{gap:8px}.d{gap:var(--app-space-2, 8px)}`,
    );
    const delta = added(before, after).map((i) => ({ file, ...i }));
    assert.equal(delta.length, 4);
    assert.equal(delta.filter((i) => i.level === "error").length, 1);
    assert.deepEqual(reviewSummary(delta), [
      {
        group: "gap",
        count: 2,
        files: 1,
        distinct: 1,
        common: "gap: 8px",
        repeats: 2,
        first: file + ":1",
      },
    ]);
    assert.deepEqual(
      delta.filter((i) => i.declaration === "gap: 8px").map((i) => i.line),
      [1, 2],
    );
  });
}
