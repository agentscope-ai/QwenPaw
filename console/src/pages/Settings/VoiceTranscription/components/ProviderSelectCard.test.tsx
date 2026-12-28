// @vitest-environment jsdom
// The page owns the method explanation and the unselected warning.
// This field owns its label, option identity and empty-provider recovery.
import { describe, it, expect, vi, afterEach } from "vitest";
import { render, fireEvent, cleanup } from "@testing-library/react";
import type { TranscriptionProvider } from "../useVoiceTranscription";

vi.mock("react-i18next", () => {
  // Built once per factory call so `t` keeps a stable identity across renders.
  const t = (key: string, opts?: Record<string, unknown>) =>
    opts ? `${key}:${JSON.stringify(opts)}` : key;
  return {
    useTranslation: () => ({
      t,
      i18n: { resolvedLanguage: "en", changeLanguage: vi.fn(), language: "en" },
    }),
  };
});

import { ProviderSelectCard } from "./ProviderSelectCard";

const TWO_PROVIDERS: TranscriptionProvider[] = [
  { id: "openai", name: "OpenAI", available: true },
  { id: "ollama", name: "Ollama Local", available: true },
];

function renderCard(props: {
  availableProviders?: TranscriptionProvider[];
  selectedProviderId?: string;
  onProviderChange?: (id: string) => void;
}) {
  const onProviderChange = props.onProviderChange ?? vi.fn();
  const view = render(
    <ProviderSelectCard
      availableProviders={props.availableProviders ?? TWO_PROVIDERS}
      selectedProviderId={props.selectedProviderId ?? ""}
      onProviderChange={onProviderChange}
    />,
  );
  return { ...view, onProviderChange };
}

function selectOf(container: HTMLElement): HTMLElement | null {
  return container.querySelector(".ant-select");
}

/** Opens the dropdown; antd renders the options into the document body. */
function openDropdown(container: HTMLElement): void {
  fireEvent.mouseDown(
    container.querySelector(".ant-select-selector") as HTMLElement,
  );
}

function optionsOf(): HTMLElement[] {
  return Array.from(document.querySelectorAll(".ant-select-item-option"));
}

afterEach(cleanup);

describe("ProviderSelectCard", () => {
  it("associates the field label with the provider picker", () => {
    const { getByLabelText } = renderCard({});
    expect(getByLabelText("voiceTranscription.providerLabel")).toHaveRole(
      "combobox",
    );
  });

  it("renders a select and no warning when providers exist", () => {
    const { container } = renderCard({ availableProviders: TWO_PROVIDERS });
    expect(selectOf(container)).not.toBeNull();
    expect(container.querySelector(".ant-alert")).toBeNull();
  });

  it("renders one provider as a select too", () => {
    const { container } = renderCard({
      availableProviders: [TWO_PROVIDERS[0]],
    });
    expect(selectOf(container)).not.toBeNull();
    expect(container.querySelector(".ant-alert")).toBeNull();
  });

  it("renders a warning and no select when there are no providers", () => {
    const { container } = renderCard({ availableProviders: [] });
    expect(selectOf(container)).toBeNull();
    const alert = container.querySelector(".ant-alert");
    expect(alert).not.toBeNull();
    expect(alert?.className).toContain("ant-alert-warning");
  });

  it("keeps the empty-state warning to a message only", () => {
    const { container } = renderCard({ availableProviders: [] });
    const alert = container.querySelector(".ant-alert");
    expect(alert?.querySelector(".ant-alert-message")?.textContent).toBe(
      "voiceTranscription.noProvidersWarning",
    );
    expect(alert?.querySelector(".ant-alert-description")).toBeNull();
  });

  it("shows an icon on the empty-state warning", () => {
    const { container } = renderCard({ availableProviders: [] });
    expect(container.querySelectorAll(".ant-alert-icon")).toHaveLength(1);
  });

  it("shows the translated placeholder while nothing is selected", () => {
    const { container } = renderCard({ selectedProviderId: "" });
    expect(
      container.querySelector(".ant-select-selection-placeholder")?.textContent,
    ).toBe("voiceTranscription.providerPlaceholder");
    expect(container.querySelector(".ant-select-selection-item")).toBeNull();
  });

  it("shows the selected provider name instead of the placeholder", () => {
    const { container } = renderCard({ selectedProviderId: "ollama" });
    const item = container.querySelector(".ant-select-selection-item");
    expect(item?.textContent).toBe("Ollama Local");
    expect(
      container.querySelector(".ant-select-selection-placeholder"),
    ).toBeNull();
  });

  it("lists one option per provider, in the order given", () => {
    const { container } = renderCard({});
    openDropdown(container);
    expect(optionsOf().map((node) => node.textContent)).toEqual([
      "OpenAI",
      "Ollama Local",
    ]);
  });

  it("keeps two same-named providers distinct by the id each one emits", () => {
    const onProviderChange = vi.fn();
    const { container } = renderCard({
      availableProviders: [
        { id: "a", name: "Same Name", available: true },
        { id: "b", name: "Same Name", available: true },
      ],
      selectedProviderId: "",
      onProviderChange,
    });
    openDropdown(container);
    const options = optionsOf();
    expect(options).toHaveLength(2);
    expect(options.map((node) => node.textContent)).toEqual([
      "Same Name · a",
      "Same Name · b",
    ]);
    expect(options.map((node) => node.getAttribute("title"))).toEqual([
      "Same Name · a",
      "Same Name · b",
    ]);

    fireEvent.click(options[0]);
    expect(onProviderChange.mock.calls[0][0]).toBe("a");
    fireEvent.click(options[1]);
    expect(onProviderChange.mock.calls[1][0]).toBe("b");
  });

  it("lists no option when there are no providers", () => {
    const { container } = renderCard({ availableProviders: [] });
    // No select is rendered at all, so the dropdown can never be opened.
    expect(container.querySelector(".ant-select-selector")).toBeNull();
    expect(optionsOf()).toHaveLength(0);
  });

  it("emits the raw provider id when an option is picked", () => {
    const onProviderChange = vi.fn();
    const { container } = renderCard({
      selectedProviderId: "openai",
      onProviderChange,
    });
    openDropdown(container);
    fireEvent.click(optionsOf()[1]);
    expect(onProviderChange).toHaveBeenCalledTimes(1);
    expect(onProviderChange.mock.calls[0][0]).toBe("ollama");
  });

  it("passes antd's option data through as the second argument", () => {
    const onProviderChange = vi.fn();
    const { container } = renderCard({
      selectedProviderId: "openai",
      onProviderChange,
    });
    openDropdown(container);
    // A different option: antd emits nothing when the current value is re-picked.
    fireEvent.click(optionsOf()[1]);
    // The product forwards `onChange` itself rather than unwrapping it, so the
    // parent sees antd's full signature (measured: `{ key, value, children }`).
    const second = onProviderChange.mock.calls[0][1] as Record<string, unknown>;
    expect(second.value).toBe("ollama");
    expect(second.children).toBe("Ollama Local");
  });

  it("emits nothing when the already-selected provider is picked again", () => {
    const onProviderChange = vi.fn();
    const { container } = renderCard({
      selectedProviderId: "openai",
      onProviderChange,
    });
    openDropdown(container);
    fireEvent.click(optionsOf()[0]);
    expect(onProviderChange).not.toHaveBeenCalled();
  });

  it("emits nothing when nothing is picked", () => {
    const onProviderChange = vi.fn();
    renderCard({ onProviderChange });
    expect(onProviderChange).not.toHaveBeenCalled();
  });

  it("is full width but capped at 400px", () => {
    const { container } = renderCard({});
    expect(selectOf(container)?.getAttribute("style")).toBe(
      "width: 100%; max-width: 400px;",
    );
  });

  it("keeps focus recovery scoped to the provider field", () => {
    const { container } = renderCard({});
    expect(
      container.querySelector('[data-voice-field="provider"]'),
    ).toContainElement(selectOf(container));
  });
});
