const ARTIFACT_PATH = String.raw`/api/console/artifacts/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/download`;
const CANONICAL_ARTIFACT = new RegExp(`^${ARTIFACT_PATH}$`, "i");
const MAX_SERIALIZED_DELIVERY_CHARS = 128 * 1024;

export type ArtifactDeliveryReference =
  | { status: "none" }
  | { status: "ambiguous" }
  | { status: "resolved"; url: string };

/** Find one version across media and text without treating either as authority. */
export function artifactDeliveryReference(
  result: unknown,
): ArtifactDeliveryReference {
  let blocks: unknown = result;
  if (typeof blocks === "string") {
    if (blocks.length >= MAX_SERIALIZED_DELIVERY_CHARS)
      return { status: "none" };
    try {
      blocks = JSON.parse(blocks);
    } catch {
      return { status: "none" };
    }
  }
  if (!Array.isArray(blocks)) return { status: "none" };

  const urls = new Set<string>();
  for (const block of blocks) {
    if (!block || typeof block !== "object") continue;
    const item = block as Record<string, unknown>;
    if (item.source && typeof item.source === "object") {
      const source = item.source as Record<string, unknown>;
      if (typeof source.url === "string" && CANONICAL_ARTIFACT.test(source.url))
        urls.add(source.url.toLowerCase());
    }
    if (typeof item.text === "string") {
      for (const match of item.text.matchAll(
        new RegExp(
          String.raw`(?:^|[\s(])(${ARTIFACT_PATH})(?=$|[\s)\]])`,
          "gi",
        ),
      ))
        urls.add(match[1].toLowerCase());
    }
  }
  if (urls.size > 1) return { status: "ambiguous" };
  return urls.size === 1
    ? { status: "resolved", url: [...urls][0] }
    : { status: "none" };
}
