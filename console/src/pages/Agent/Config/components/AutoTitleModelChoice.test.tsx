import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));

vi.mock("@/pages/Chat/ModelSelector/useEligibleProviders", () => ({
  useProviderCatalog: () => ({
    providers: [
      {
        id: "cheap",
        name: "Cheap Provider",
        api_key: "key",
        models: [{ id: "T1", name: "Title Model" }],
        extra_models: [],
      },
    ],
  }),
}));

vi.mock("@/pages/Chat/ModelSelector/ModelChoice", () => ({
  ModelChoice: ({
    label,
    onChange,
    resetOption,
  }: {
    label: string;
    onChange: (slot: { provider_id: string; model: string }) => void;
    resetOption?: { label: string; onReset: () => void };
  }) => (
    <div>
      <span data-testid="label">{label}</span>
      <button
        type="button"
        onClick={() => onChange({ provider_id: "cheap", model: "T1" })}
      >
        pick
      </button>
      <button type="button" onClick={() => resetOption?.onReset()}>
        reset
      </button>
    </div>
  ),
}));

import { AutoTitleModelChoice } from "./AutoTitleModelChoice";

describe("AutoTitleModelChoice", () => {
  beforeEach(() => vi.clearAllMocks());

  it("uses the follow-main label when no title model is configured", () => {
    render(<AutoTitleModelChoice value={null} onChange={vi.fn()} />);
    expect(screen.getByTestId("label")).toHaveTextContent(
      "agentConfig.autoGenerateSessionTitleModelUseMain",
    );
  });

  it("shows the configured provider and model and forwards picks and resets", async () => {
    const user = userEvent.setup();
    const onChange = vi.fn();
    render(
      <AutoTitleModelChoice
        value={{ provider_id: "cheap", model: "T1" }}
        onChange={onChange}
      />,
    );
    expect(screen.getByTestId("label")).toHaveTextContent(
      "Cheap Provider / Title Model",
    );
    await user.click(screen.getByRole("button", { name: "pick" }));
    expect(onChange).toHaveBeenCalledWith({
      provider_id: "cheap",
      model: "T1",
    });
    await user.click(screen.getByRole("button", { name: "reset" }));
    expect(onChange).toHaveBeenLastCalledWith(null);
  });
});
