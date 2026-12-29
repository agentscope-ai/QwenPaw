import { lazy, Suspense, type ComponentProps } from "react";

type CodeProps = ComponentProps<
  typeof import("@agentscope-ai/chat/lib/Markdown/core/components/CodeBlock").default
>;

function PlainCode({ children, className }: CodeProps) {
  return <code className={className}>{children}</code>;
}

const CodeBlock = lazy(() =>
  import("@agentscope-ai/chat/lib/Markdown/core/components/CodeBlock").catch(
    () => ({ default: PlainCode }),
  ),
);

export default function LazyChatCode(props: CodeProps) {
  return (
    <Suspense fallback={<PlainCode {...props} />}>
      <CodeBlock {...props} />
    </Suspense>
  );
}
