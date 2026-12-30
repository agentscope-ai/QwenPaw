import {
  Suspense,
  useEffect,
  useRef,
  useState,
  type ComponentProps,
} from "react";

type Renderer = typeof import("./ConversationRichMarkdown");
type MarkdownProps = ComponentProps<Renderer["ConversationMarkdown"]>;

let renderer: Renderer | undefined;
let pending: Promise<void> | undefined;

function loadRenderer() {
  pending ??= import("./ConversationRichMarkdown")
    .then((module) => {
      renderer = module;
    })
    .catch(() => undefined);
  return pending;
}

/** Replacing the source node destroys a native selection, including a pending quote. */
function useSelectableSource() {
  const source = useRef<HTMLDivElement>(null);
  const [rich, setRich] = useState(renderer);
  useEffect(() => {
    if (rich) return;
    const node = source.current;
    if (!node) return;
    const doc = node.ownerDocument;
    let disposed = false;
    const upgrade = () => {
      if (disposed || !renderer) return;
      const selection = doc.getSelection();
      if (
        selection &&
        !selection.isCollapsed &&
        selection.rangeCount &&
        selection.getRangeAt(0).intersectsNode(node)
      ) {
        doc.addEventListener("selectionchange", upgrade);
        return;
      }
      doc.removeEventListener("selectionchange", upgrade);
      setRich(renderer);
    };
    void loadRenderer().then(upgrade);
    return () => {
      disposed = true;
      doc.removeEventListener("selectionchange", upgrade);
    };
  }, [rich]);
  return { source, rich };
}

function Markdown({
  children,
  scope,
}: {
  children: string;
  scope?: Omit<MarkdownProps, "children">;
}) {
  const { source, rich } = useSelectableSource();
  const fallback = (
    <div
      ref={source}
      style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}
    >
      {children}
    </div>
  );
  if (!rich) return fallback;
  return (
    <Suspense fallback={fallback}>
      {scope ? (
        <rich.ConversationMarkdown {...scope}>
          {children}
        </rich.ConversationMarkdown>
      ) : (
        <rich.ConversationReadonlyMarkdown>
          {children}
        </rich.ConversationReadonlyMarkdown>
      )}
    </Suspense>
  );
}

export function ConversationMarkdown({ children, ...scope }: MarkdownProps) {
  return <Markdown scope={scope}>{children}</Markdown>;
}

export function ConversationReadonlyMarkdown({
  children,
}: {
  children: string;
}) {
  return <Markdown>{children}</Markdown>;
}
