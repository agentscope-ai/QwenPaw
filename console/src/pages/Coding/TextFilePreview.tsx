import { lazy, Suspense } from "react";
import { useTheme } from "../../contexts/ThemeContext";
import { getLanguage } from "./getLanguage";

const PreviewEditor = lazy(async () => {
  await import("../../monacoSetup");
  return import("@monaco-editor/react");
});

const MAX_HIGHLIGHT_CHARS = 1024 * 1024;

export default function TextFilePreview({
  path,
  content,
  className,
}: {
  path: string;
  content: string;
  className: string;
}) {
  const { isDark } = useTheme();
  const language = getLanguage(path);
  const plain = <pre className={className}>{content}</pre>;
  if (language === "plaintext" || content.length > MAX_HIGHLIGHT_CHARS) {
    return plain;
  }
  return (
    <Suspense fallback={plain}>
      <PreviewEditor
        key={path}
        language={language}
        value={content}
        loading={plain}
        theme={isDark ? "vs-dark" : "light"}
        options={{
          ariaLabel: path,
          readOnly: true,
          domReadOnly: true,
          minimap: { enabled: false },
          scrollBeyondLastLine: false,
          wordWrap: "on",
        }}
      />
    </Suspense>
  );
}
