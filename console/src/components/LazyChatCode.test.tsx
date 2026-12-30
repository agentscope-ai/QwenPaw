import { act, cleanup, render, screen } from "@testing-library/react";
import { Element, Text } from "domhandler";
import { afterEach, expect, it, vi } from "vitest";

const modulePath = "@agentscope-ai/chat/lib/Markdown/core/components/CodeBlock";

function createDomNode(text: string, className = "language-js") {
  return new Element("code", { class: className }, [new Text(text)]);
}

afterEach(() => {
  cleanup();
  vi.doUnmock(modulePath);
  vi.resetModules();
});

it("keeps source readable while loading and forwards the original props", async () => {
  const load = vi.fn(() => ({
    default: (props: { className: string; children: string }) => (
      <pre className={props.className}>{props.children}</pre>
    ),
  }));
  vi.doMock(modulePath, load);
  const { default: Code } = await import("./LazyChatCode");
  expect(load).not.toHaveBeenCalled();
  render(
    <Code
      className="language-js"
      domNode={createDomNode("const x = 1")}
      streamStatus="done"
    >
      const x = 1
    </Code>,
  );
  expect(screen.getByText("const x = 1").tagName).toBe("CODE");
  const highlighted = await screen.findByText("const x = 1", {
    selector: "pre",
  });
  expect(highlighted.className).toBe("language-js");
});

it("preserves text if the code renderer cannot load", async () => {
  const load = vi.fn(() => {
    throw new Error("chunk unavailable");
  });
  vi.doMock(modulePath, load);
  const { default: Code } = await import("./LazyChatCode");
  render(
    <Code domNode={createDomNode("<source>", "")} streamStatus="done">
      {"<source>"}
    </Code>,
  );
  await act(async () => {
    await vi.waitFor(() => expect(load).toHaveBeenCalledOnce());
  });
  expect(screen.getByText("<source>").tagName).toBe("CODE");
});
