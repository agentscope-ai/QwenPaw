// Local governance tool. Parse UI surfaces without executing application code.
import { createRequire } from "node:module";
import { execFileSync } from "node:child_process";
import { appendFileSync, readFileSync, lstatSync } from "node:fs";
import { fileURLToPath, pathToFileURL } from "node:url";
import { added } from "../../console/scripts/design-system/rules.mjs";

const root = fileURLToPath(new URL("../../console/", import.meta.url));
const ts = createRequire(root + "package.json")("typescript");
const copyProps = new Set(["placeholder", "aria-label", "title", "alt"]);
const toast =
  /^(message|toast|notification)\.(error|warning|success|info|open)$/;
const readLiteral = (node) => {
  if (node && ts.isJsxExpression(node)) node = node.expression;
  if (!node) return "";
  if (ts.isStringLiteralLike(node) || ts.isJsxText(node)) return node.text;
  if (ts.isTemplateExpression(node))
    return [
      node.head.text,
      ...node.templateSpans.map((x) => x.literal.text),
    ].join(" ");
  return "";
};

export function findings(file, text) {
  const source = ts.createSourceFile(file, text, ts.ScriptTarget.Latest, true);
  if (source.parseDiagnostics.length) throw Error("Cannot parse " + file);
  const out = [];
  function record(kind, node) {
    const value = readLiteral(node).trim().replace(/\s+/g, " ");
    if (!/\p{L}/u.test(value)) return;
    // Names, identifiers and examples need human classification.
    const action =
      /^(save|cancel|retry|delete|install|uninstall|update|search|enable|disable|create|edit|remove|close|copy|confirm|保存|取消|重试|删除|安装|卸载|更新|搜索|启用|禁用|创建|编辑|移除|关闭|复制|确认)[.。…]*$/i;
    const level = kind !== "alt" && action.test(value) ? "error" : "review";
    out.push({
      key: kind + " " + value,
      kind,
      level,
      line:
        source.getLineAndCharacterOfPosition(node.getStart(source)).line + 1,
    });
  }
  function visit(n) {
    if (
      ts.isJsxElement(n) &&
      /^(code|pre|script|style)$/.test(n.openingElement.tagName.getText(source))
    )
      return;
    if (
      ts.isJsxText(n) ||
      (ts.isJsxExpression(n) && !ts.isJsxAttribute(n.parent))
    )
      record("text", n);
    if (ts.isJsxAttribute(n) && copyProps.has(n.name.text))
      record(n.name.text, n.initializer);
    if (ts.isCallExpression(n) && toast.test(n.expression.getText(source))) {
      const arg = n.arguments[0];
      if (arg && ts.isObjectLiteralExpression(arg)) {
        for (const prop of arg.properties)
          if (
            ts.isPropertyAssignment(prop) &&
            ["message", "description", "content"].includes(prop.name.text)
          )
            record("notice", prop.initializer);
      } else record("notice", arg);
    }
    ts.forEachChild(n, visit);
  }
  visit(source);
  return out;
}

export function check(base) {
  if (!base) throw Error("Set DS_BASE to the pre-change commit or merge base.");
  const git = (...args) =>
    execFileSync("git", args, {
      encoding: "utf8",
      cwd: root,
      maxBuffer: 32 * 1024 * 1024,
    });
  const list = (...args) =>
    git(...args)
      .split("\0")
      .filter(Boolean);
  const ref = git(
    "rev-parse",
    "--verify",
    "--end-of-options",
    base + "^{commit}",
  ).trim();
  const prior = new Set(
    list("ls-tree", "-r", "-z", "--name-only", ref, "--", "src"),
  );
  const files = new Set([
    ...list(
      "diff",
      "--relative",
      "--no-renames",
      "--diff-filter=ACMT",
      "--name-only",
      "-z",
      ref,
      "--",
      "src",
    ),
    ...list("ls-files", "--others", "--exclude-standard", "-z", "--", "src"),
  ]);
  let checked = 0,
    errors = 0,
    reviews = 0;
  for (const path of files) {
    if (!/\.[jt]sx?$/.test(path) || /\.(test|spec)\.|\/__tests__\//.test(path))
      continue;
    if (!lstatSync(root + path).isFile())
      throw Error("Unsupported file: " + path);
    const before = prior.has(path)
      ? findings(path, git("show", ref + ":./" + path))
      : [];
    const after = findings(path, readFileSync(root + path, "utf8"));
    checked++;
    for (const item of added(before, after)) {
      if (item.level === "error") errors++;
      else reviews++;
      console.log(
        item.level,
        path + ":" + item.line,
        item.kind,
        "verify locale source",
      );
    }
  }
  console.log({ base: ref, checked, errors, reviews });
  if (process.env.DS_REPORT)
    appendFileSync(process.env.DS_REPORT, `copy=${reviews}\n`);
  return errors ? 1 : 0;
}
if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href)
  process.exitCode = check(process.env.DS_BASE);
