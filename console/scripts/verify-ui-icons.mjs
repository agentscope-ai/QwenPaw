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

  function add(literal, ...binding) {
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
      specifier,
      location: `${path}:${line + 1}:${character + 1}`,
    });
  }

  function addBindings(literal, kind, bindings, typeOnly) {
    if (ts.isNamedImports(bindings) || ts.isNamedExports(bindings)) {
      if (bindings.elements.length === 0) add(literal, kind, typeOnly);
      for (const element of bindings.elements) {
        add(
          literal,
          kind,
          typeOnly || element.isTypeOnly,
          (element.propertyName ?? element.name).text,
          ...(kind === "export" ? [element.name.text] : []),
        );
      }
    } else {
      add(literal, kind, typeOnly, "*");
    }
  }

  function visit(node) {
    if (ts.isImportDeclaration(node)) {
      const { importClause: clause, moduleSpecifier: literal } = node;
      if (!clause) add(literal, "side effect");
      if (clause?.name) add(literal, "default", clause.isTypeOnly);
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
        add(node.moduleSpecifier, "export all", node.isTypeOnly);
      }
    } else if (
      ts.isImportEqualsDeclaration(node) &&
      ts.isExternalModuleReference(node.moduleReference)
    ) {
      add(node.moduleReference.expression, "import equals", node.isTypeOnly);
    } else if (
      ts.isImportTypeNode(node) &&
      ts.isLiteralTypeNode(node.argument)
    ) {
      add(node.argument.literal, "import type expression");
    } else if (ts.isCallExpression(node)) {
      const callee = node.expression;
      if (callee.kind === ts.SyntaxKind.ImportKeyword) {
        add(node.arguments[0], "dynamic import");
      } else if (ts.isIdentifier(callee) && callee.text === "require") {
        add(node.arguments[0], "require");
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
  const deletedBlobs = new Map();
  const changed = [];

  for (let i = 0; i < changes.length - 1; ) {
    const [, , oldBlob, newBlob, status] = changes[i++].split(" ");
    const from = changes[i++];
    const to = status.startsWith("R") ? changes[i++] : from;
    if (!isProductionSource(to)) continue;
    if (status === "D") {
      deletedBlobs.set(oldBlob, (deletedBlobs.get(oldBlob) ?? 0) + 1);
    } else {
      changed.push({ status, from, to, newBlob });
    }
  }

  const violations = [];
  for (const { status, from, to, newBlob } of changed) {
    // Compare bindings instead of diff lines so reformatting and renames do
    // not make an existing reference new, but additional bindings still do.
    const existing = new Map();
    if (status !== "A" && isProductionSource(from)) {
      for (const { key } of references(from, git("show", `${base}:${from}`))) {
        existing.set(key, (existing.get(key) ?? 0) + 1);
      }
    }
    const added = [];
    for (const ref of references(to, git("show", `${target}:${to}`))) {
      const remaining = existing.get(ref.key) ?? 0;
      if (remaining > 0) existing.set(ref.key, remaining - 1);
      else added.push(ref);
    }

    // Git can report an exact move over a tracked file as D + M, not R.
    // Consume the deleted blob once so an extra copy still counts as new.
    const availableMoves = deletedBlobs.get(newBlob) ?? 0;
    if (status === "M" && added.length && availableMoves) {
      deletedBlobs.set(newBlob, availableMoves - 1);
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
