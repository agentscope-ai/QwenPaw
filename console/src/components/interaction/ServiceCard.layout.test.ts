import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";

const componentDir = join(process.cwd(), "src/components/interaction");
const stylesSource = readFileSync(
  join(componentDir, "ServiceCard.module.less"),
  "utf8",
);
const componentSource = readFileSync(
  join(componentDir, "ServiceCard.tsx"),
  "utf8",
);

function readRule(selector: string): string {
  const start = stylesSource.indexOf(`${selector} {`);
  expect(start).toBeGreaterThanOrEqual(0);
  const open = stylesSource.indexOf("{", start);
  const end = stylesSource.indexOf("}", open);
  return stylesSource.slice(start, end + 1);
}

describe("ServiceCard grid alignment", () => {
  it("stretches the motion wrapper to fill the card's grid row", () => {
    expect(componentSource).toMatch(
      /<motion\.div\s+layout\s+className=\{styles\.wrapper\}/,
    );
    const wrapper = readRule(".wrapper");
    expect(wrapper).toMatch(/display:\s*grid/);
    expect(wrapper).toMatch(/height:\s*100%/);
    expect(wrapper).toMatch(/min-width:\s*0/);
  });

  it("pins the actions to the bottom so cards with wrapped metadata align", () => {
    const card = readRule(".card");
    expect(card).toMatch(/display:\s*flex/);
    expect(card).toMatch(/flex-direction:\s*column/);
    expect(card).toMatch(/height:\s*100%/);
    expect(readRule(".actions")).toMatch(/margin-top:\s*auto/);
  });
});
