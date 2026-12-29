import {
  createContext,
  lazy,
  memo,
  Suspense,
  useContext,
  useRef,
  useMemo,
  type ComponentProps,
} from "react";
import { useTranslation } from "react-i18next";
import { MessageReferences, referenceChips } from "./messageReferences";
import ReactMarkdown, { type ExtraProps } from "react-markdown";
import { ToolMarkdownParser } from "./toolMarkdownParser";
import { UserMessageContext, userLineBreaks } from "./userLineBreaks";
import remarkGfm from "remark-gfm";
import remarkMath from "remark-math";
import remarkMathDelimiters from "./remarkMathDelimiters";
import { externalLinkMarkdownComponents } from "../../../../components/Markdown/externalLinkComponents";
import { SourceFrame } from "../../../../components/RenderableCodeBlock/SourceFrame";
import { sourceStyle } from "../../../../components/RenderableCodeBlock/sourceStyle";
import { resolveLanguage } from "../../../../components/RenderableCodeBlock/language";
import {
  CodeBlockSlot,
  StableCodeBlocks,
} from "../../../../pages/Chat/StableCodeBlocks";
import { useChatListSnapshot } from "../../../../plugins/registry/useChatExtensions";
import type { ChatListSnapshot } from "../../../../plugins/registry/chatExtensions";
import { CodeCopyButton } from "./CodeCopyButton";
import { useScrollEdges } from "./useScrollEdges";
import styles from "./ConversationRichMarkdown.module.less";
import { ConversationPluginSurface } from "./ConversationChrome";

interface SourceCodeProps {
  source: string;
  language: string;
}

function SourceCode({ source, language }: SourceCodeProps) {
  return (
    <SourceFrame language={language}>
      <pre style={{ ...sourceStyle, whiteSpace: "pre", overflowX: "auto" }}>
        <code className={language ? `language-${language}` : undefined}>
          {source.replace(/\n$/, "")}
        </code>
      </pre>
    </SourceFrame>
  );
}

// History stays readable while optional highlighting/diagram code loads.
const EnhancedCode = lazy(() =>
  import("../../../../components/RenderableCodeBlock/RenderableCodeBlock")
    .then(({ RenderableCodeBlock }) => ({
      default: ({ source, language }: SourceCodeProps) => (
        <RenderableCodeBlock
          block
          lang={language}
          virtualize
          copyButton={<CodeCopyButton source={source} />}
        >
          {source}
        </RenderableCodeBlock>
      ),
    }))
    .catch(() => ({ default: SourceCode })),
);

function MathSource({ source }: { source: string; displayMode: boolean }) {
  return <code>{source}</code>;
}
const EnhancedMath = lazy(() =>
  import("./ConversationMath").catch(() => ({ default: MathSource })),
);
function MathText(props: { source: string; displayMode: boolean }) {
  return (
    <Suspense fallback={<MathSource {...props} />}>
      <EnhancedMath {...props} />
    </Suspense>
  );
}

function InlineCode({
  node,
  children,
  className,
  ...props
}: ComponentProps<"code"> & ExtraProps) {
  const classes = className?.split(/\s+/);
  if (
    node &&
    (classes?.includes("math-inline") || classes?.includes("math-display"))
  )
    return (
      <MathText
        source={String(children)}
        displayMode={Boolean(classes?.includes("math-display"))}
      />
    );
  return (
    <code
      {...props}
      className={[styles.inlineCode, className].filter(Boolean).join(" ")}
    >
      {children}
    </code>
  );
}

interface MarkdownContext {
  entries: ChatListSnapshot["response.codeBlocks"];
  messageId: string;
  contentId: string;
  agentId: string;
  chatId: string;
  isStreaming: boolean;
}
const Context = createContext<MarkdownContext | null>(null);

function CodeBlock({
  node,
  children,
  ...props
}: ComponentProps<"pre"> & ExtraProps) {
  const context = useContext(Context);
  const code = node?.children.find(
    (child) => child.type === "element" && child.tagName === "code",
  );
  if (
    code?.type !== "element" ||
    code.children.some((child) => child.type !== "text")
  )
    return <pre {...props}>{children}</pre>;
  const language = resolveLanguage(
    undefined,
    Array.isArray(code.properties.className)
      ? code.properties.className.join(" ")
      : "",
  );
  const source = code.children
    .map((child) => (child.type === "text" ? child.value : ""))
    .join("")
    .replace(/\n$/, "");
  if (
    Array.isArray(code.properties.className) &&
    code.properties.className.includes("math-display")
  )
    return <MathText source={source} displayMode />;
  const fallback = () => (
    <Suspense fallback={<SourceCode source={source} language={language} />}>
      <EnhancedCode source={source} language={language} />
    </Suspense>
  );
  const entry = context?.entries
    .slice()
    .reverse()
    .find((item) => item.item.language === language);
  const offset = node?.position?.start.offset;
  if (!context || !entry || offset === undefined) return fallback();
  const blockId = `${context.contentId}:code:${offset}`;
  const Renderer = entry.item.render;
  return (
    <CodeBlockSlot id={blockId}>
      <ConversationPluginSurface
        entry={entry}
        field="response.codeBlocks"
        fallback={fallback()}
      >
        <Renderer
          source={source}
          language={language}
          isStreaming={context.isStreaming}
          messageId={context.messageId}
          blockId={blockId}
          agentId={context.agentId}
          sessionId={context.chatId}
          fallback={fallback}
        />
      </ConversationPluginSurface>
    </CodeBlockSlot>
  );
}
function MarkdownTable({
  node,
  ...props
}: ComponentProps<"table"> & ExtraProps) {
  void node;
  const { t } = useTranslation();
  const viewport = useRef<HTMLDivElement>(null);
  const table = useRef<HTMLTableElement>(null);
  const edges = useScrollEdges(viewport, table);
  return (
    <div className={styles.tableFrame} data-edges={edges}>
      <div
        ref={viewport}
        data-conversation-table=""
        className={styles.tableScroll}
        role={edges ? "group" : undefined}
        aria-label={
          edges
            ? t("chat.scrollableTable", "可用左右方向键滚动表格")
            : undefined
        }
        tabIndex={edges ? 0 : undefined}
      >
        <table ref={table} {...props} />
      </div>
    </div>
  );
}

function ReferenceButton({ value }: ComponentProps<"button">) {
  return useContext(MessageReferences)?.render(Number(value));
}

const components = {
  table: MarkdownTable,
  ...externalLinkMarkdownComponents,
  pre: CodeBlock,
  code: InlineCode,
};
const remarkPlugins = [remarkGfm, remarkMath, remarkMathDelimiters];

// A streaming sibling must not reparse settled prose. Context consumers
// still receive reference edits and code plugin updates.
const Prose = memo(function Prose({ children }: { children: string }) {
  const references = useContext(MessageReferences);
  const parser = useContext(ToolMarkdownParser);
  const user = useContext(UserMessageContext);
  return (
    <div className={styles.prose}>
      <ReactMarkdown
        remarkPlugins={parser ? [...remarkPlugins, parser] : remarkPlugins}
        components={
          references ? { ...components, button: ReferenceButton } : components
        }
        rehypePlugins={[
          ...(references ? [referenceChips(references.parts)] : []),
          ...(user ? [userLineBreaks] : []),
        ]}
      >
        {children}
      </ReactMarkdown>
    </div>
  );
});

/** Main-chat only: interactive code plugins receive an explicit canonical scope. */
export function ConversationMarkdown({
  children,
  messageId,
  contentIndex,
  agentId,
  chatId,
  isStreaming,
}: {
  children: string;
  messageId: string;
  contentIndex: number;
  agentId: string;
  chatId: string;
  isStreaming: boolean;
}) {
  const entries = useChatListSnapshot()["response.codeBlocks"];
  const contentId = JSON.stringify([agentId, chatId, messageId, contentIndex]);
  const context = useMemo(
    () => ({ entries, messageId, contentId, agentId, chatId, isStreaming }),
    [entries, messageId, contentId, agentId, chatId, isStreaming],
  );
  return (
    <Context.Provider value={context}>
      <StableCodeBlocks key={contentId}>
        <Prose>{children}</Prose>
      </StableCodeBlocks>
    </Context.Provider>
  );
}

/** Default viewer rendering deliberately clears any inherited interactive scope. */
export function ConversationReadonlyMarkdown({
  children,
}: {
  children: string;
}) {
  return (
    <Context.Provider value={null}>
      <Prose>{children}</Prose>
    </Context.Provider>
  );
}
