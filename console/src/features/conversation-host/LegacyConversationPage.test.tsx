import { useContext } from "react";
import { LegacyToolRenderers } from "../../components/Chat/ToolCards/shared/ToolDetailContext";
import { render, screen } from "@testing-library/react";
import { it, expect, vi } from "vitest";
import { ChatAnywhereSessionsContext } from "@agentscope-ai/chat/lib/AgentScopeRuntimeWebUI/core/Context/ChatAnywhereSessionsContext";
import { useHostCurrentSession } from "../../plugins/hostSdk/hooks";
import LegacyConversationPage from "./LegacyConversationPage";

const route = vi.hoisted(() => ({ id: "first" as string | undefined }));

function PluginProbe() {
  const session = useHostCurrentSession();
  const legacy = useContext(LegacyToolRenderers);
  return <span data-legacy-tools={!!legacy}>{session?.id ?? "empty"}</span>;
}

vi.mock("../../pages/Chat/ChatRouteGate", () => ({
  default: function LegacyGate() {
    return (
      <ChatAnywhereSessionsContext.Provider
        value={{
          sessions: [],
          setSessions: vi.fn(),
          getSessions: () => [],
          currentSessionId: route.id,
          setCurrentSessionId: vi.fn(),
          getCurrentSessionId: () => route.id ?? "",
        }}
      >
        <PluginProbe />
      </ChatAnywhereSessionsContext.Provider>
    );
  },
}));

it("observes the nearest legacy SDK provider only inside the legacy page", () => {
  const tree = () => (
    <>
      <PluginProbe />
      <LegacyConversationPage />
    </>
  );
  const view = render(tree());
  expect(screen.getByText("first")).toHaveAttribute(
    "data-legacy-tools",
    "true",
  );
  expect(screen.getByText("empty")).toHaveAttribute(
    "data-legacy-tools",
    "false",
  );
  expect(screen.getByText("empty")).toBeVisible();
  route.id = "second";
  view.rerender(tree());
  expect(screen.queryByText("first")).toBeNull();
  expect(screen.getByText("second")).toBeVisible();
  route.id = undefined;
  view.rerender(tree());
  expect(screen.getAllByText("empty")).toHaveLength(2);
  view.rerender(<PluginProbe />);
  expect(screen.getByText("empty")).toBeVisible();
});
