import { execFileSync } from "node:child_process";
import ts from "typescript";

const prohibitedPackages = [
  "@agentscope-ai/icons",
  "@ant-design/icons",
  "@ant-design/icons-svg",
  "@fortawesome",
  "@heroicons/react",
  "@iconify/react",
  "@iconify-icons",
  "@mui/icons-material",
  "@phosphor-icons/react",
  "@primer/octicons-react",
  "@radix-ui/react-icons",
  "@tabler/icons-react",
  "phosphor-react",
  "react-icons",
];

function isProductionSource(path) {
  return (
    path.startsWith("console/src/") &&
    /\.[cm]?[jt]sx?$/.test(path) &&
    !/\.(?:d|test|spec)\.[cm]?[jt]sx?$/.test(path) &&
    !path.startsWith("console/src/test/") &&
    !path.startsWith("console/src/pages/Chat/tests/") &&
    !/\/(?:__tests__|__mocks__|__fixtures__)\//.test(path)
  );
}

function references(path, text) {
  const source = ts.createSourceFile(path, text, ts.ScriptTarget.Latest, true);
  const result = [];

  function add(literal, binding, typeOnly = false) {
    if (!literal || !ts.isStringLiteralLike(literal)) return;
    const specifier = literal.text;
    if (
      !prohibitedPackages.some(
        (pkg) => specifier === pkg || specifier.startsWith(`${pkg}/`),
      )
    ) {
      return;
    }
    const { line, character } = source.getLineAndCharacterOfPosition(
      literal.getStart(source),
    );
    result.push({
      key: JSON.stringify([specifier, ...binding]),
      typeOnly,
      specifier,
      location: `${path}:${line + 1}:${character + 1}`,
    });
  }

  function addBindings(literal, kind, bindings, typeOnly) {
    if (ts.isNamedImports(bindings) || ts.isNamedExports(bindings)) {
      if (bindings.elements.length === 0) add(literal, [kind], typeOnly);
      for (const element of bindings.elements) {
        add(
          literal,
          [
            kind,
            (element.propertyName ?? element.name).text,
            ...(kind === "export" ? [element.name.text] : []),
          ],
          typeOnly || element.isTypeOnly,
        );
      }
    } else if (ts.isNamespaceExport(bindings)) {
      add(literal, ["export namespace", bindings.name.text], typeOnly);
    } else {
      add(literal, [kind, "*"], typeOnly);
    }
  }

  function visit(node) {
    if (ts.isImportDeclaration(node)) {
      const { importClause: clause, moduleSpecifier: literal } = node;
      if (!clause) add(literal, ["side effect"]);
      if (clause?.name) {
        add(literal, ["default"], clause.isTypeOnly);
      }
      if (clause?.namedBindings) {
        addBindings(literal, "import", clause.namedBindings, clause.isTypeOnly);
      }
    } else if (ts.isExportDeclaration(node)) {
      if (node.exportClause) {
        addBindings(
          node.moduleSpecifier,
          "export",
          node.exportClause,
          node.isTypeOnly,
        );
      } else {
        add(node.moduleSpecifier, ["export all"], node.isTypeOnly);
      }
    } else if (
      ts.isImportEqualsDeclaration(node) &&
      ts.isExternalModuleReference(node.moduleReference)
    ) {
      add(node.moduleReference.expression, ["import equals"], node.isTypeOnly);
    } else if (
      ts.isImportTypeNode(node) &&
      ts.isLiteralTypeNode(node.argument)
    ) {
      add(node.argument.literal, ["import type expression"], true);
    } else if (ts.isCallExpression(node)) {
      const callee = node.expression;
      if (callee.kind === ts.SyntaxKind.ImportKeyword) {
        add(node.arguments[0], ["dynamic import"]);
      } else if (ts.isIdentifier(callee) && callee.text === "require") {
        add(node.arguments[0], ["require"]);
      }
    }
    ts.forEachChild(node, visit);
  }

  visit(source);
  return result;
}

function check(baseRef, targetRef) {
  const cwd = execFileSync("git", ["rev-parse", "--show-toplevel"], {
    encoding: "utf8",
  }).replace(/\r?\n$/, "");
  const git = (...args) => execFileSync("git", args, { cwd, encoding: "utf8" });
  const resolve = (ref) =>
    git("rev-parse", "--verify", "--end-of-options", `${ref}^{commit}`).trim();
  const base = resolve(baseRef);
  const target = resolve(targetRef);
  const changes = git(
    "diff",
    "--no-ext-diff",
    "--raw",
    "--no-abbrev",
    "-z",
    "--find-renames",
    "--diff-filter=ADMRT",
    base,
    target,
    "--",
    "console/src/",
  ).split("\0");
  const moveSources = new Map();
  const recordMoveSource = (blob) => {
    moveSources.set(blob, (moveSources.get(blob) ?? 0) + 1);
  };
  const changed = [];

  for (let i = 0; i < changes.length - 1; ) {
    const [, , oldBlob, newBlob, status] = changes[i++].split(" ");
    const from = changes[i++];
    const to = status.startsWith("R") ? changes[i++] : from;
    if (!isProductionSource(to)) continue;
    if (status === "D") {
      recordMoveSource(oldBlob);
    } else {
      changed.push({ status, from, to, oldBlob, newBlob });
    }
  }

  const additions = [];
  for (const { status, from, to, oldBlob, newBlob } of changed) {
    // Compare bindings instead of diff lines so reformatting and renames do
    // not make an existing reference new, but additional bindings still do.
    // Runtime references only match prior runtime references; a runtime
    // import cannot be grandfathered by a prior type-only import.
    const existing = new Map();
    if (status !== "A" && isProductionSource(from)) {
      for (const { key, typeOnly } of references(
        from,
        git("show", `${base}:${from}`),
      )) {
        const counts = existing.get(key) ?? { runtime: 0, typeOnly: 0 };
        counts[typeOnly ? "typeOnly" : "runtime"] += 1;
        existing.set(key, counts);
      }
    }
    const current = references(to, git("show", `${target}:${to}`));
    // A move can leave a forwarding module at the original path.
    if (status === "M" && existing.size > 0 && current.length === 0) {
      recordMoveSource(oldBlob);
    }

    const added = [];
    for (const ref of current.filter((item) => !item.typeOnly)) {
      const counts = existing.get(ref.key);
      if (counts?.runtime > 0) counts.runtime -= 1;
      else added.push(ref);
    }
    for (const ref of current.filter((item) => item.typeOnly)) {
      const counts = existing.get(ref.key);
      if (counts?.typeOnly > 0) counts.typeOnly -= 1;
      else if (counts?.runtime > 0) counts.runtime -= 1;
      else added.push(ref);
    }
    if (added.length) additions.push({ status, newBlob, added });
  }

  // Exact moves can appear as D + M or M + A. Each source covers one target.
  const violations = [];
  for (const { status, newBlob, added } of additions) {
    const availableMoves = moveSources.get(newBlob) ?? 0;
    if ((status === "A" || status === "M") && availableMoves > 0) {
      moveSources.set(newBlob, availableMoves - 1);
      continue;
    }
    for (const ref of added) violations.push(ref);
  }

  return violations;
}

try {
  const [base, target = "HEAD", ...extra] = process.argv.slice(2);
  if (!base || extra.length) {
    throw new Error("Usage: npm run verify:ui-icons -- <base> [<target>]");
  }
  const violations = check(base, target);
  for (const { location, specifier } of violations) {
    console.error(
      `${location}: New reference to ${specifier}; use lucide-react for Console UI icons.`,
    );
  }
  if (violations.length) process.exitCode = 1;
  else
    console.log("Console icon policy passed (no new prohibited references).");
} catch (error) {
  console.error(`Console icon policy could not run: ${error.message}`);
  process.exitCode = 1;
}
