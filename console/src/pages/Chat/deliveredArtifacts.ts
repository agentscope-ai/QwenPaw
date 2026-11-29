import { artifactDeliveryReference } from "../../features/files-workspace/artifactDelivery";

export interface DeliveredArtifact {
  name: string;
  /** Null blocks filename fallback for an unresolved delivery in this response. */
  url: string | null;
}

export function artifactDisplayName(value: string): string {
  try {
    return decodeURIComponent(value);
  } catch {
    return value;
  }
}

function record(value: unknown): Record<string, unknown> {
  return value && typeof value === "object"
    ? (value as Record<string, unknown>)
    : {};
}

/** Only successful delivery tools establish which files this response published. */
export function deliveredArtifactsFromMessages(
  messages: unknown[],
): DeliveredArtifact[] {
  const artifacts: DeliveredArtifact[] = [];
  for (const message of messages) {
    const content = record(message).content;
    if (!Array.isArray(content)) continue;
    for (const block of content) {
      const data = record(record(block).data);
      if (
        data.name !== "send_file_to_user" ||
        data.state !== "success" ||
        typeof data.output !== "string"
      )
        continue;
      try {
        const output: unknown = JSON.parse(data.output);
        if (!Array.isArray(output)) continue;
        const reference = artifactDeliveryReference(output);
        const blocked =
          reference.status === "ambiguous" ||
          data.artifact_reference_status === "ambiguous" ||
          data.artifact_reference_status === "unavailable";
        if (blocked) {
          artifacts.push({ name: "", url: null });
          continue;
        }
        if (reference.status !== "resolved") continue;
        const media = output
          .map(record)
          .filter((item) => typeof record(item.source).url === "string");
        if (media.length !== 1) continue;
        const block = media[0];
        const sourceUrl = String(record(block.source).url);
        const explicitName =
          typeof block.name === "string" ? block.name : block.filename;
        const name =
          typeof explicitName === "string" && explicitName
            ? explicitName
            : sourceUrl.startsWith("/api/")
            ? ""
            : artifactDisplayName(
                new URL(sourceUrl).pathname.split("/").pop() || "",
              );
        if (name) artifacts.push({ name, url: reference.url });
      } catch {
        // Malformed or incomplete streaming results cannot authorize a link.
      }
    }
  }
  return artifacts;
}
