// @vitest-environment jsdom
import { render, waitFor } from "@testing-library/react";
import { beforeAll, describe, expect, it } from "vitest";
import ReactMarkdown from "react-markdown";
import rehypeKatex from "rehype-katex";
import remarkMath from "remark-math";

import {
  ConversationMarkdown,
  ConversationReadonlyMarkdown,
} from "../../features/conversation/components/plugins/ConversationMarkdown";

// Exercise the real wrappers without timing Vite's cold module transforms.
// Separate failure tests cover the readable fallback when imports reject.
beforeAll(async () => {
  await Promise.all([
    import(
      "../../features/conversation/components/plugins/ConversationRichMarkdown"
    ),
    import("../../features/conversation/components/plugins/ConversationMath"),
  ]);
});

const MainMarkdown = ({ children }: { children: string }) => (
  <ConversationMarkdown
    agentId="agent"
    chatId="chat"
    messageId="message"
    contentIndex={0}
    isStreaming={false}
  >
    {children}
  </ConversationMarkdown>
);
const ReferenceMarkdown = ({ children }: { children: string }) => (
  <ReactMarkdown remarkPlugins={[remarkMath]} rehypePlugins={[rehypeKatex]}>
    {children}
  </ReactMarkdown>
);

describe.each([
  { name: "reference", Markdown: ReferenceMarkdown },
  { name: "main chat", Markdown: MainMarkdown },
  { name: "read-only viewer", Markdown: ConversationReadonlyMarkdown },
])("$name Markdown math rendering", ({ Markdown }) => {
  it("renders inline and block formulas with KaTeX", async () => {
    const { container } = render(
      <Markdown>{"Inline $E=mc^2$\n\n$$\n\\int_0^1 x\\,dx\n$$"}</Markdown>,
    );

    await waitFor(() =>
      expect(container.querySelectorAll(".katex")).toHaveLength(2),
    );
    expect(container.querySelector(".katex-display")).toBeInTheDocument();
  });

  it("keeps plain Markdown and fenced code unchanged", async () => {
    const { container } = render(
      <Markdown>{"**Plain text**\n\n```text\n$not-math$\n```"}</Markdown>,
    );

    await waitFor(() =>
      expect(container.querySelector("strong")).toHaveTextContent("Plain text"),
    );
    expect(container.querySelector(".katex")).not.toBeInTheDocument();
    expect(container.querySelector("code")).toHaveTextContent("$not-math$");
  });
  it("does not enable links from untrusted math commands", async () => {
    const { container } = render(
      <Markdown>{String.raw`$\href{javascript:alert(1)}{click}$`}</Markdown>,
    );
    await waitFor(() =>
      expect(container.querySelector(".katex")).toBeInTheDocument(),
    );
    expect(container.querySelector("a")).toBeNull();
  });
});

describe.each([
  { name: "main chat", Markdown: MainMarkdown },
  { name: "read-only viewer", Markdown: ConversationReadonlyMarkdown },
])("$name existing LaTeX delimiters", ({ Markdown }) => {
  it("renders parenthesized and multiline bracketed math without changing code", async () => {
    const { container } = render(
      <Markdown>
        {[
          String.raw`Inline \(a_1^2\).`,
          String.raw`\[
\frac{1}{2}
\]`,
          "`" + String.raw`\(literal\)` + "`",
          "```text\n" + String.raw`\[code\]` + "\n```",
        ].join("\n\n")}
      </Markdown>,
    );
    await waitFor(() =>
      expect(container.querySelectorAll(".katex")).toHaveLength(2),
    );
    expect(container.querySelectorAll(".katex-display")).toHaveLength(1);
    expect(container.textContent).toContain(String.raw`\(literal\)`);
    expect(container.textContent).toContain(String.raw`\[code\]`);
  });
  it("retains the existing align-star environment rendering", async () => {
    const { container } = render(
      <Markdown>{String.raw`\[\begin{align*}a &= b \\ c &= d\end{align*}\]`}</Markdown>,
    );
    await waitFor(() =>
      expect(container.querySelector(".katex")).toBeInTheDocument(),
    );
    expect(container.querySelector(".katex-error")).toBeNull();
    expect(container.querySelector(".katex-display")).toBeInTheDocument();
  });
  it("keeps escaped and incomplete delimiters readable without swallowing later text", async () => {
    const { container } = render(
      <Markdown>{String.raw`\\(escaped\\) and \(unfinished

Later paragraph`}</Markdown>,
    );
    expect(container.querySelector(".katex")).toBeNull();
    await waitFor(() =>
      expect(container.querySelectorAll("p")).toHaveLength(2),
    );
    expect(container.textContent).toContain("escaped");
    expect(container.textContent).toContain("unfinished");
    expect(container.textContent).toContain("Later paragraph");
  });
});
