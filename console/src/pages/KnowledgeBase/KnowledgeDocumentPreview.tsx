import FilePreview, { getPreviewType } from "../Coding/FilePreview";
import KnowledgeTextPreview from "./KnowledgeTextPreview";
import type { KnowledgeTextPage } from "../../api/modules/knowledge";

interface Props {
  name: string;
  originalUrl?: string;
  revision: number;
  load: (offset: number, signal: AbortSignal) => Promise<KnowledgeTextPage>;
}

export default function KnowledgeDocumentPreview({
  name,
  originalUrl,
  revision,
  load,
}: Props) {
  const type = getPreviewType(name);
  if (originalUrl && (type === "pdf" || type === "image")) {
    return (
      <FilePreview
        filePath={name}
        content=""
        binaryUrl={originalUrl}
        workspaceBacked={false}
      />
    );
  }
  return <KnowledgeTextPreview name={name} load={load} revision={revision} />;
}
