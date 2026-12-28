import { posix as path } from "node:path";
import { Linter } from "eslint";
import tseslint from "typescript-eslint";
import less from "less";

function page(file) {
  const [, group, leaf] = /^src\/pages\/([^/]+)\/?([^/]*)/.exec(file) ?? [];
  if (!group) return null;
  return ["Agent", "Control", "Settings"].includes(group)
    ? group + "/" + leaf
    : group;
}
function resolve(file, source) {
  const clean = source.split(/[?#]/)[0];
  if (clean.startsWith("@/")) return path.join("src", clean.slice(2));
  if (clean.startsWith(".")) return path.join(path.dirname(file), clean);
  return clean;
}
const primitive = (file) =>
  /^src\/components\/(interaction|PageShell|PageHeader|InlineHelp)\//.test(
    file,
  );

function boundary(file, source) {
  const to = resolve(file, source);
  if (!page(to)) return;
  if (primitive(file)) return "primitive-page " + to;
  // A flat page's script and stylesheet have different file extensions.
  if (/\.[jt]sx?$/.test(file)) {
    const stem = file.replace(/\.[jt]sx?$/, "");
    if (to === stem + ".module.less" || to === stem + ".module.css") return;
  }
  if (page(file) && page(file) !== page(to) && /\.module\.(less|css)$/.test(to))
    return "private-style " + to;
}

// Match known runtime imports, never infer an icon from a JSX component name.
function iconImports(file, node, specifier) {
  const pkg = specifier.split(/[?#]/)[0];
  if (
    !(
      primitive(file) ||
      /^src\/pages\/(Agent|Settings|SettingsCenter|Control\/(?:Channels|CronJobs|Heartbeat)|Market|AppCenter|CommunityFeedback|Import|Inbox|Files)\//.test(
        file,
      )
    ) ||
    !/^@ant-design\/icons(?:\/|$)/.test(pkg) ||
    node.importKind === "type" ||
    node.exportKind === "type"
  )
    return [];
  if (!node.specifiers?.length) return [pkg + " *"];
  return node.specifiers
    .filter((s) => s.importKind !== "type" && s.exportKind !== "type")
    .map((s) => {
      const symbol =
        s.imported ?? (s.type === "ExportSpecifier" ? s.local : null);
      return (
        pkg +
        " " +
        (symbol?.name ??
          symbol?.value ??
          (s.type === "ImportDefaultSpecifier" ? "default" : "*"))
      );
    });
}
// Standalone ESLint pass: compare identical diagnostics against the base revision.
function script(file, text) {
  const findings = [];
  const rule = {
    create(ctx) {
      const names = new Map();
      function dependency(node, localCall = false) {
        const { source } = node;
        const specifier =
          source?.type === "TemplateLiteral" &&
          source.expressions.length === 0 &&
          source.quasis.length === 1
            ? source.quasis[0].value.cooked
            : source?.value;
        if (typeof specifier !== "string") return;
        const message = boundary(file, specifier);
        if (message) ctx.report({ node: source, message });
        if (localCall) return;
        for (const item of iconImports(file, node, specifier))
          ctx.report({ node: source, message: "icon-source " + item });
      }
      return {
        ImportDeclaration(n) {
          dependency(n);
          for (const spec of n.specifiers) {
            if (spec.type === "ImportSpecifier")
              names.set(spec.local.name, spec.imported.name);
          }
        },
        ExportNamedDeclaration: dependency,
        ExportAllDeclaration: dependency,
        ImportExpression: dependency,
        CallExpression(n) {
          if (n.callee.name !== "require") return;
          const source = n.arguments[0];
          // Local functions named require are not package loaders. Keep
          // existing page-boundary diagnostics independent of this check.
          const ref = ctx.sourceCode
            .getScope(n)
            .references.find((r) => r.identifier === n.callee);
          dependency({ source }, Boolean(ref?.resolved?.defs.length));
        },
        JSXOpeningElement(n) {
          const name = names.get(n.name.name) ?? n.name.name;
          if (
            page(file) &&
            (["InputNumber", "Tooltip", "Drawer", "Modal"].includes(name) ||
              (name === "input" &&
                n.attributes.some(
                  (a) => a.name?.name === "type" && a.value?.value === "number",
                )))
          )
            findings.push({
              level: "review",
              line: n.loc.start.line,
              key: "control " + name,
            });
        },
      };
    },
  };
  const messages = new Linter().verify(
    text,
    {
      files: ["**/*.{tsx,ts,jsx,js}"],
      languageOptions: { parser: tseslint.parser },
      plugins: { design: { rules: { boundary: rule } } },
      rules: { "design/boundary": "error" },
    },
    { filename: file, allowInlineConfig: false },
  );
  for (const m of messages) {
    if (m.ruleId !== "design/boundary") throw Error(file + ": " + m.message);
    findings.push({ level: "error", line: m.line, key: m.message });
  }
  return findings;
}
// Only the declared 4px-scale token with its own exact fallback is redundant.
// Keep the original diagnostic key for baseline matching and --all.
function matchesSpacingScale(value) {
  const rest = value.replace(
    /var\(--app-space-(1|2|3|4|5|6|8|10|12)(?:,\s*(\d+)px)?\)/g,
    (match, step, pixels) =>
      pixels === undefined || Number(pixels) === 4 * Number(step) ? "0" : match,
  );
  return /^0(?:\s+0){0,3}$/.test(rest);
}

async function styles(file, text) {
  const findings = [];
  // Parse only. Never compile, evaluate inline JS or load referenced files.
  const root = await less.parse(text, {
    processImports: false,
    javascriptEnabled: false,
  });
  function visit(node, parent) {
    const selector =
      node.selectors?.map((s) => s.toCSS().trim()).join(",") || "";
    const scope = selector ? parent + " " + selector : parent;
    const line = () => text.slice(0, node.getIndex()).split("\n").length;
    if (node.type === "Import") {
      const target = node.path?.type === "Url" ? node.path.value : node.path;
      const source = target?.value;
      if (typeof source === "string") {
        const key = boundary(file, source);
        if (key) findings.push({ level: "error", line: line(), key });
      }
    }
    if (node.type === "Declaration" && !node.variable) {
      const name =
        typeof node.name === "string"
          ? node.name
          : node.name.map((x) => x.value).join("");
      const value = node.value.toCSS().trim();
      const raw = value.replace(/var\(--[\w-]+\)/g, "");
      // Only the central palette and shared adapters own state paint.
      const paintTarget = scope.replace(/:(?:not|has)\([^()]*\)/g, "");
      const switchPart =
        /\[role=["']?switch["']?\]|\.(?:qwenpaw|ant)-switch\b/.test(
          paintTarget,
        );
      const pressedView =
        /\.(?:viewToggleBtnActive|viewToggle|views)\b/.test(scope) &&
        /aria-pressed|viewToggleBtnActive/.test(scope);
      if (
        page(file) &&
        (/^--app-(?:switch-|control-(?:ink|fill)$)/.test(name) ||
          (switchPart && /^background(?:-color)?$/.test(name)) ||
          (pressedView && /^(?:background(?:-color)?|color)$/.test(name)))
      )
        findings.push({
          level: "error",
          line: line(),
          key: "state-paint " + scope + " " + name,
        });
      let kind;
      if (/^border(?:-\w+)*-radius$/.test(name) && /\d+(px|rem|em)\b/.test(raw))
        kind = "radius";
      else if (
        /^(?:gap|row-gap|column-gap|padding|margin)(?:-|$)/.test(name) &&
        /\d+(px|rem|em)\b/.test(raw)
      )
        kind = "spacing";
      else if (/^(?:box|text)-shadow$/.test(name) && raw && raw !== "none")
        kind = "shadow";
      else if (
        /^(?:background|border|outline|color|fill|stroke)/.test(name) &&
        /#(?:[\da-f]{3,8})\b|(?:rgb|hsl)a?\(/i.test(raw)
      )
        kind = "color";
      if (kind)
        findings.push({
          level: "review",
          line: line(),
          key: kind + scope + " " + name + ": " + value,
          declaration: name + ": " + value,
          ...(kind === "spacing" && matchesSpacingScale(value)
            ? { matchedFallback: true }
            : {}),
        });
    }
    for (const child of node.rules ?? []) visit(child, scope);
  }
  visit(root, "");
  return findings;
}
export function inspect(file, text) {
  return /\.(css|less)$/.test(file) ? styles(file, text) : script(file, text);
}
export function added(before, after) {
  const remaining = new Map();
  for (const { key } of before)
    remaining.set(key, (remaining.get(key) || 0) + 1);
  return after.filter(({ key }) => {
    if (!remaining.get(key)) return true;
    remaining.set(key, remaining.get(key) - 1);
    return false;
  });
}

// Group only the display. Keep every changed selector and occurrence in added().
export function reviewSummary(items) {
  const rows = new Map();
  for (const {
    file,
    line,
    key,
    declaration,
    level,
    matchedFallback,
  } of items) {
    if (level !== "review" || matchedFallback) continue;
    const kind = key.split(" ")[0];
    const group =
      kind === "spacing" ? declaration.match(/gap|padding|margin/)[0] : kind;
    const row = rows.get(group) ?? {
      count: 0,
      files: new Set(),
      examples: new Map(),
    };
    row.count++;
    row.files.add(file);
    const cause = declaration ?? key;
    const example = row.examples.get(cause) ?? {
      count: 0,
      location: file + ":" + line,
    };
    example.count++;
    row.examples.set(cause, example);
    rows.set(group, row);
  }
  return [...rows].map(([group, row]) => {
    const [common, example] = [...row.examples].sort(
      (a, b) => b[1].count - a[1].count,
    )[0];
    return {
      group,
      count: row.count,
      files: row.files.size,
      distinct: row.examples.size,
      common,
      repeats: example.count,
      first: example.location,
    };
  });
}
