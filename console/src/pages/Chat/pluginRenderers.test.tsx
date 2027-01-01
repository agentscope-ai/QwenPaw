import React, { useEffect, useMemo, useState } from "react";
import { describe, it, expect, beforeEach, vi } from "vitest";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { chatExtensions } from "../../plugins/registry/chatExtensions";
import { useChatListSnapshot } from "../../plugins/registry/useChatExtensions";
import { ChatList } from "../../plugins/registry/slotKeys";
import { auditStore } from "../../plugins/registry/audit";
import {
  buildChatCards,
  buildCustomToolRenderConfig,
  wrapPluginComponent,
} from "./pluginRenderers";

beforeEach(() => {
  chatExtensions.__resetForTests();
  auditStore.clear();
});

describe("wrapPluginComponent", () => {
  it("returns the same wrapped component identity for identical inputs", () => {
    const Demo: React.FC<{ label?: string }> = ({ label }) => (
      <span>{label}</span>
    );
    const first = wrapPluginComponent("p1", "customToolRender:demo", Demo);
    const second = wrapPluginComponent("p1", "customToolRender:demo", Demo);
    expect(second).toBe(first);
  });

  it("returns distinct wrappers when component, pluginId, or slot differs", () => {
    const CompA: React.FC<Record<string, unknown>> = () => <div />;
    const CompB: React.FC<Record<string, unknown>> = () => <div />;

    const base = wrapPluginComponent("p1", "customToolRender:tool_a", CompA);
    const diffComp = wrapPluginComponent(
      "p1",
      "customToolRender:tool_a",
      CompB,
    );
    const diffPlugin = wrapPluginComponent(
      "p2",
      "customToolRender:tool_a",
      CompA,
    );
    const diffSlot = wrapPluginComponent("p1", "cards:tool_a", CompA);

    expect(diffComp).not.toBe(base);
    expect(diffPlugin).not.toBe(base);
    expect(diffSlot).not.toBe(base);
  });

  it("isolates plugin render errors inside PluginSlotBoundary", () => {
    const spy = vi.spyOn(console, "error").mockImplementation(() => {});
    const Broken: React.FC<Record<string, unknown>> = () => {
      throw new Error("plugin exploded");
    };
    const Wrapped = wrapPluginComponent(
      "p-broken",
      "customToolRender:boom",
      Broken,
    );

    render(
      <div>
        <span data-testid="host-sibling">alive</span>
        <Wrapped />
      </div>,
    );

    expect(screen.getByTestId("host-sibling")).toHaveTextContent("alive");
    expect(auditStore.overrides()).toEqual(
      expect.arrayContaining([
        expect.objectContaining({
          kind: "chat.error",
          pluginId: "p-broken",
          field: "customToolRender:boom",
          detail: "plugin exploded",
        }),
      ]),
    );
    spy.mockRestore();
  });
});

describe("buildCustomToolRenderConfig and buildChatCards", () => {
  it("preserves component references across unrelated registry mutations and updates on replacement", () => {
    const BuiltinTool: React.FC<Record<string, unknown>> = () => (
      <div>builtin</div>
    );
    const QuestionModalV1: React.FC<Record<string, unknown>> = () => (
      <div>v1</div>
    );
    const QuestionModalV2: React.FC<Record<string, unknown>> = () => (
      <div>v2</div>
    );
    const OtherTool: React.FC<Record<string, unknown>> = () => <div>other</div>;
    const CustomCard: React.FC<Record<string, unknown>> = () => <div>card</div>;
    const BaseCard: React.FC<Record<string, unknown>> = () => <div>base</div>;

    const builtinTools = { builtin_tool: BuiltinTool };
    const baseCards = { BaseCard };

    const disposeQ1 = chatExtensions.addToolRender(
      "plugin-q",
      "question_modal",
      QuestionModalV1,
    );
    const disposeCard = chatExtensions.addCard(
      "plugin-c",
      "custom_card",
      CustomCard,
    );

    const snap1 = chatExtensions.getListSnapshot();
    const tools1 = buildCustomToolRenderConfig(
      builtinTools,
      snap1[ChatList.customToolRender],
    );
    const cards1 = buildChatCards(baseCards, snap1[ChatList.cards]);

    expect(tools1.builtin_tool).toBe(BuiltinTool);
    expect(cards1.BaseCard).toBe(BaseCard);
    // Unregistered tools still resolve through withGenericFallback
    expect(typeof tools1.unregistered_tool).toBe("function");

    // Mutate an unrelated extension list AND register another tool
    const disposeOtherTool = chatExtensions.addToolRender(
      "plugin-other",
      "other_tool",
      OtherTool,
    );
    chatExtensions.addAction("plugin-other", {
      id: "other-action",
      onClick: () => {},
    });

    const snap2 = chatExtensions.getListSnapshot();
    const tools2 = buildCustomToolRenderConfig(
      builtinTools,
      snap2[ChatList.customToolRender],
    );
    const cards2 = buildChatCards(baseCards, snap2[ChatList.cards]);

    expect(tools2.question_modal).toBe(tools1.question_modal);
    expect(cards2.custom_card).toBe(cards1.custom_card);
    expect(tools2.other_tool).toBeDefined();

    // Replacing question_modal with a new component produces a new wrapper
    disposeQ1.dispose();
    chatExtensions.addToolRender("plugin-q", "question_modal", QuestionModalV2);
    const snap3 = chatExtensions.getListSnapshot();
    const tools3 = buildCustomToolRenderConfig(
      builtinTools,
      snap3[ChatList.customToolRender],
    );
    expect(tools3.question_modal).not.toBe(tools1.question_modal);

    // Disposing the card removes it cleanly while keeping base cards intact
    disposeCard.dispose();
    disposeOtherTool.dispose();
    const snap4 = chatExtensions.getListSnapshot();
    const cards4 = buildChatCards(baseCards, snap4[ChatList.cards]);
    expect(cards4.custom_card).toBeUndefined();
    expect(cards4.BaseCard).toBe(BaseCard);
  });

  it("keeps mounted custom tool input focused and un-remounted across unrelated host re-renders", () => {
    let toolMounts = 0;
    let toolUnmounts = 0;
    let cardMounts = 0;
    let cardUnmounts = 0;

    const QuestionModal: React.FC<Record<string, unknown>> = () => {
      const [draft, setDraft] = useState("");
      useEffect(() => {
        toolMounts += 1;
        return () => {
          toolUnmounts += 1;
        };
      }, []);
      return (
        <input
          data-testid="question-modal-input"
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
        />
      );
    };

    const CustomCard: React.FC<Record<string, unknown>> = () => {
      const [note, setNote] = useState("");
      useEffect(() => {
        cardMounts += 1;
        return () => {
          cardUnmounts += 1;
        };
      }, []);
      return (
        <input
          data-testid="plugin-card-input"
          value={note}
          onChange={(e) => setNote(e.target.value)}
        />
      );
    };

    const disposeTool = chatExtensions.addToolRender(
      "plugin-q",
      "question_modal",
      QuestionModal,
    );
    chatExtensions.addCard("plugin-c", "custom_card", CustomCard);

    const EMPTY_TOOLS: Record<string, React.FC<Record<string, unknown>>> = {};
    const BASE_CARDS: Record<
      string,
      React.ComponentType<Record<string, unknown>>
    > = {};
    const observedToolConfigs: Array<Record<string, React.FC<unknown>>> = [];
    const observedCardConfigs: Array<
      Record<string, React.ComponentType<unknown>>
    > = [];

    function HostHarness() {
      const [unrelatedTick, setUnrelatedTick] = useState(0);
      const extLists = useChatListSnapshot();
      const extCustomToolRender = extLists[ChatList.customToolRender];
      const extCards = extLists[ChatList.cards];

      const customToolRenderConfig = useMemo(
        () => buildCustomToolRenderConfig(EMPTY_TOOLS, extCustomToolRender),
        [extCustomToolRender],
      );
      const cards = useMemo(
        () => buildChatCards(BASE_CARDS, extCards),
        [extCards],
      );

      // Recompute an outer options object on every unrelated tick, just like
      // ChatPage's options useMemo does when chat/session state changes.
      const options = useMemo(
        () => ({
          tick: unrelatedTick,
          customToolRenderConfig,
          cards,
        }),
        [unrelatedTick, customToolRenderConfig, cards],
      );

      observedToolConfigs.push(
        options.customToolRenderConfig as Record<string, React.FC<unknown>>,
      );
      observedCardConfigs.push(
        options.cards as Record<string, React.ComponentType<unknown>>,
      );

      const ToolComponent = options.customToolRenderConfig.question_modal;
      const CardComponent = options.cards.custom_card;

      return (
        <div>
          <button
            type="button"
            data-testid="rerender-host"
            onClick={() => setUnrelatedTick((n) => n + 1)}
          >
            tick:{options.tick}
          </button>
          {ToolComponent ? <ToolComponent /> : null}
          {CardComponent ? <CardComponent /> : null}
        </div>
      );
    }

    render(<HostHarness />);

    const toolInput = screen.getByTestId(
      "question-modal-input",
    ) as HTMLInputElement;
    const cardInput = screen.getByTestId(
      "plugin-card-input",
    ) as HTMLInputElement;

    toolInput.focus();
    fireEvent.change(toolInput, { target: { value: "typing answer..." } });
    expect(document.activeElement).toBe(toolInput);
    expect(toolMounts).toBe(1);
    expect(toolUnmounts).toBe(0);
    expect(cardMounts).toBe(1);
    expect(cardUnmounts).toBe(0);

    // Simulate repeated unrelated ChatPage options recomputations
    fireEvent.click(screen.getByTestId("rerender-host"));
    fireEvent.click(screen.getByTestId("rerender-host"));

    expect(screen.getByTestId("rerender-host")).toHaveTextContent("tick:2");
    expect(observedToolConfigs[observedToolConfigs.length - 1]).toBe(
      observedToolConfigs[0],
    );
    expect(observedCardConfigs[observedCardConfigs.length - 1]).toBe(
      observedCardConfigs[0],
    );
    expect(screen.getByTestId("question-modal-input")).toBe(toolInput);
    expect(screen.getByTestId("plugin-card-input")).toBe(cardInput);
    expect(document.activeElement).toBe(toolInput);
    expect(toolInput.value).toBe("typing answer...");
    expect(toolMounts).toBe(1);
    expect(toolUnmounts).toBe(0);
    expect(cardMounts).toBe(1);
    expect(cardUnmounts).toBe(0);

    // Even an unrelated plugin list mutation keeps question_modal mounted and focused
    act(() => {
      chatExtensions.addToolRender("plugin-other", "other_tool", () => (
        <div>other</div>
      ));
      chatExtensions.addAction("plugin-other", {
        id: "a1",
        onClick: () => {},
      });
    });

    expect(screen.getByTestId("question-modal-input")).toBe(toolInput);
    expect(document.activeElement).toBe(toolInput);
    expect(toolInput.value).toBe("typing answer...");
    expect(toolMounts).toBe(1);
    expect(toolUnmounts).toBe(0);
    expect(cardMounts).toBe(1);
    expect(cardUnmounts).toBe(0);

    // Replacing question_modal with a new component properly swaps the rendered UI
    const QuestionModalV2: React.FC<Record<string, unknown>> = () => (
      <div data-testid="question-modal-v2">updated</div>
    );
    act(() => {
      disposeTool.dispose();
      chatExtensions.addToolRender(
        "plugin-q",
        "question_modal",
        QuestionModalV2,
      );
    });

    expect(screen.getByTestId("question-modal-v2")).toHaveTextContent(
      "updated",
    );
    expect(toolUnmounts).toBe(1);
  });
});
