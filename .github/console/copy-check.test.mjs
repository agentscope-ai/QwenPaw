import { test } from "node:test";
import assert from "node:assert/strict";
import { findings } from "./copy-check.mjs";
import { added } from "../../console/scripts/design-system/rules.mjs";

const scan = (text) => findings("src/pages/Demo.tsx", text);
test("hard-coded action names in JSX, attributes and notifications", () => {
  for (const text of [
    "<button>Install</button>",
    '<a>{"删除"}</a>',
    '<input placeholder="Search..."/>',
    '<i aria-label={"复制"}/>',
    '<span title="Update"/>',
    'toast.info("重试")',
    'notification.open({message:"保存"})',
    'message.error("Retry")',
  ])
    assert.deepEqual(
      scan(text).map((x) => x.level),
      ["error"],
      text,
    );
});
test("translated expressions, upstream payloads and code examples", () => {
  assert.deepEqual(scan('<button title={t("save")}>{row.name}</button>'), []);
  assert.deepEqual(scan("<pre>Install</pre>"), []);
  assert.deepEqual(scan('message.info(t("retry"))'), []);
  assert.deepEqual(
    scan("<b>Whisper</b>").map((x) => x.level),
    ["review"],
  );
  assert.deepEqual(
    scan('<img alt="Install"/>').map((x) => x.level),
    ["review"],
  );
  assert.deepEqual(
    findings("hook.ts", 'toast.error("Try again later")').map((x) => x.level),
    ["review"],
  );
});
test("same file delta counts repeated actions and rejects malformed sources", () => {
  const prev = scan("<b>Save</b>");
  assert.equal(added(prev, scan("<><b>Save</b><b>Save</b></>")).length, 1);
  assert.equal(added(prev, prev).length, 0);
  assert.throws(() => scan("<button>"), /Cannot parse/);
});
