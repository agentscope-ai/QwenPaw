import { expect, it } from "vitest";
import { artifactDeliveryReference } from "./artifactDelivery";

const first =
  "/api/console/artifacts/aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa/download";
const second =
  "/api/console/artifacts/bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb/download";

it("uses the sole stable media reference without requiring legacy success text to contain an ID", () => {
  expect(
    artifactDeliveryReference([
      { type: "data", source: { url: first } },
      { type: "text", text: "File sent successfully." },
    ]),
  ).toEqual({ status: "resolved", url: first });
});

it("preserves the valid delivery ID accompanying a migrated absolute file URL", () => {
  expect(
    artifactDeliveryReference(
      JSON.stringify([
        { type: "data", source: { url: "file:///C:/old-server/report.pdf" } },
        {
          type: "text",
          text: `File sent successfully. Download link: ${first}\nUse this exact URL.`,
        },
      ]),
    ),
  ).toEqual({ status: "resolved", url: first });
});

it("does not choose a version when media and text identify different records", () => {
  expect(
    artifactDeliveryReference(
      JSON.stringify([
        { type: "data", source: { url: first } },
        { type: "text", text: `Download link: ${second}` },
      ]),
    ),
  ).toEqual({ status: "ambiguous" });
});

it("also detects multiple media or text references", () => {
  for (const blocks of [
    [{ source: { url: first } }, { source: { url: second } }],
    [{ text: `(${first})\n[下载](${second})` }],
  ])
    expect(artifactDeliveryReference(blocks)).toEqual({ status: "ambiguous" });
});

it("deduplicates and canonicalizes the same ID without changing its blocks", () => {
  const blocks = [
    { source: { url: first.toUpperCase() } },
    { text: `Download link: ${first}` },
  ];
  const original = JSON.stringify(blocks);
  expect(artifactDeliveryReference(blocks)).toEqual({
    status: "resolved",
    url: first,
  });
  expect(JSON.stringify(blocks)).toBe(original);
});

it("does not trust an external lookalike, an embedded path or a malformed result", () => {
  for (const result of [
    [{ source: { url: `https://external.example${first}` } }],
    [{ text: `https://external.example${first}` }],
    [{ text: `prefix${first}` }],
    [{ source: { url: `${first}/../another` } }],
    "File sent successfully.",
    "[{invalid-json]",
    JSON.stringify({ output: [{ source: { url: first } }] }),
    null,
  ])
    expect(artifactDeliveryReference(result)).toEqual({ status: "none" });
});

it("does not scan part of a large serialized result and overlook later conflicts", () => {
  expect(
    artifactDeliveryReference(
      JSON.stringify([
        { source: { url: first } },
        { text: "x".repeat(128 * 1024) },
        { source: { url: second } },
      ]),
    ),
  ).toEqual({ status: "none" });
});
