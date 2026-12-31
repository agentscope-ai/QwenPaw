// @vitest-environment jsdom
import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it } from "vitest";
import en from "@/locales/en.json";
import { BUILTIN_CARD_REGISTRY } from "./index";

it.each([
  ["get_agent_tasks", ["task-a", "task-b"], "both finished"],
  ["wait_agent", undefined, "new message"],
] as const)(
  "shows the requested tasks and output for %s",
  async (name, ids, result) => {
    const Card = BUILTIN_CARD_REGISTRY[name];
    render(
      <Card
        content={{
          type: "tool_call",
          id: "read",
          name,
          status: "done",
          params: ids ? { task_ids: ids } : {},
          result,
        }}
      />,
    );
    const title = [en.tools.catalog[name].name, ...(ids ?? [])].join(" · ");
    fireEvent.click(screen.getByText(title));
    expect(await screen.findByText(result)).toBeVisible();
  },
);
