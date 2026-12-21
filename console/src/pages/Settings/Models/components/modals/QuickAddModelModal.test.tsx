/**
 * Behavioral tests for QuickAddModelModal — cover the review items from
 * zhaozhuang521 (#8434): provider filtering via getIsConfigured, whitespace-only
 * ID rejection, duplicate ID detection, successful add, and save failure.
 */
import { describe, expect, it, vi, beforeEach } from "vitest";
import { fireEvent, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { renderWithProviders } from "@/test/common_setup";
import type { ProviderInfo } from "../../../../../api/types/provider";
import api from "../../../../../api";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string, opts?: Record<string, unknown>) =>
      opts ? `${key}:${JSON.stringify(opts)}` : key,
    i18n: { changeLanguage: vi.fn(), language: "en" },
  }),
}));

vi.mock("@agentscope-ai/design", async (importOriginal) => {
  const antd = await import("antd");
  const original = (await importOriginal()) as Record<string, unknown>;
  // Bridge to the real antd Form/Input so form validation paths execute
  // (the global design stub's Form.useForm returns [{}] without validateFields).
  return { ...original, Form: antd.Form, Input: antd.Input };
});

const messageMocks = vi.hoisted(() => ({
  success: vi.fn(),
  error: vi.fn(),
  warning: vi.fn(),
}));

vi.mock("../../../../../hooks/useAppMessage", () => ({
  useAppMessage: () => ({ message: messageMocks }),
}));

vi.mock("../../../../../api", () => ({
  default: { addModel: vi.fn().mockResolvedValue({}) },
}));

import { QuickAddModelModal } from "./QuickAddModelModal";

function makeProvider(overrides: Partial<ProviderInfo> = {}): ProviderInfo {
  return {
    id: "openai",
    name: "OpenAI",
    enabled: true,
    require_api_key: true,
    api_key: "sk-test",
    ...overrides,
  } as ProviderInfo;
}

describe("QuickAddModelModal", () => {
  const onSaved = vi.fn();
  const onClose = vi.fn();

  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("filters out unconfigured providers via getIsConfigured", () => {
    // Provider with no api_key, requires key, not OAuth → excluded
    const unconfigured = makeProvider({
      id: "nokey",
      api_key: undefined,
      require_api_key: true,
    });
    const configured = makeProvider();
    const oauth = makeProvider({
      id: "openai-chatgpt",
      name: "ChatGPT",
      api_key: undefined,
      require_api_key: true,
      oauth_connected: true,
    });
    const disabled = makeProvider({ id: "disabled", enabled: false });

    renderWithProviders(
      <QuickAddModelModal
        open
        providers={[unconfigured, configured, oauth, disabled]}
        onClose={onClose}
        onSaved={onSaved}
      />,
    );

    // Only configured + oauth should appear in the Select options
    const select = screen.getByRole("combobox");
    fireEvent.mouseDown(select);
    expect(screen.getByText("OpenAI")).toBeTruthy();
    expect(screen.queryByText("nokey")).toBeNull();
    expect(screen.queryByText("ChatGPT")).toBeTruthy();
    expect(screen.queryByText("disabled")).toBeNull();
  });

  it("rejects whitespace-only model ID on submit", async () => {
    const provider = makeProvider();
    renderWithProviders(
      <QuickAddModelModal
        open
        providers={[provider]}
        onClose={onClose}
        onSaved={onSaved}
      />,
    );

    // Select the provider
    const select = screen.getByRole("combobox");
    fireEvent.mouseDown(select);
    fireEvent.click(screen.getByText("OpenAI"));

    // Type whitespace-only ID
    const idInput = screen.getByPlaceholderText(
      "models.quickAddModelIdPlaceholder",
    );
    await userEvent.type(idInput, "   ");

    // Click Add
    fireEvent.click(screen.getByText("models.quickAddAddModel"));

    await waitFor(() => {
      // Should not call the API
      expect(api.addModel).not.toHaveBeenCalled();
    });
  });

  it("warns on duplicate model ID", async () => {
    const provider = makeProvider({
      models: [{ id: "gpt-4o", name: "GPT-4o" } as any],
    });
    renderWithProviders(
      <QuickAddModelModal
        open
        providers={[provider]}
        onClose={onClose}
        onSaved={onSaved}
      />,
    );

    const select = screen.getByRole("combobox");
    fireEvent.mouseDown(select);
    fireEvent.click(screen.getByText("OpenAI"));

    const idInput = screen.getByPlaceholderText(
      "models.quickAddModelIdPlaceholder",
    );
    await userEvent.type(idInput, "gpt-4o");

    fireEvent.click(screen.getByText("models.quickAddAddModel"));

    await waitFor(() => {
      expect(api.addModel).not.toHaveBeenCalled();
    });
  });

  it("calls api.addModel and triggers onSaved on success", async () => {
    const provider = makeProvider();
    renderWithProviders(
      <QuickAddModelModal
        open
        providers={[provider]}
        onClose={onClose}
        onSaved={onSaved}
      />,
    );

    const select = screen.getByRole("combobox");
    fireEvent.mouseDown(select);
    fireEvent.click(screen.getByText("OpenAI"));

    const idInput = screen.getByPlaceholderText(
      "models.quickAddModelIdPlaceholder",
    );
    await userEvent.type(idInput, "gpt-4o-mini");

    fireEvent.click(screen.getByText("models.quickAddAddModel"));

    await new Promise((r) => setTimeout(r, 200));
    console.log(
      "QAM_DIAG_BTN",
      JSON.stringify({
        disabled: (
          screen
            .getByText("models.quickAddAddModel")
            .closest("button") as HTMLButtonElement | null
        )?.disabled,
      }),
    );
    console.log("QAM_DIAG_ERR", JSON.stringify(messageMocks.error.mock.calls));
    console.log(
      "QAM_DIAG_WARN",
      JSON.stringify(messageMocks.warning.mock.calls),
    );
    console.log("QAM_DIAG_OK", JSON.stringify(messageMocks.success.mock.calls));
    console.log(
      "QAM_DIAG_ADDMODEL",
      JSON.stringify(vi.mocked(api.addModel).mock.calls),
    );

    await waitFor(() => {
      expect(api.addModel).toHaveBeenCalledWith("openai", {
        id: "gpt-4o-mini",
        name: "gpt-4o-mini",
      });
      expect(onSaved).toHaveBeenCalled();
      expect(onClose).toHaveBeenCalled();
    });
  });

  it("shows error when api.addModel fails", async () => {
    vi.mocked(api.addModel).mockRejectedValueOnce(new Error("save failed"));
    const provider = makeProvider();
    renderWithProviders(
      <QuickAddModelModal
        open
        providers={[provider]}
        onClose={onClose}
        onSaved={onSaved}
      />,
    );

    const select = screen.getByRole("combobox");
    fireEvent.mouseDown(select);
    fireEvent.click(screen.getByText("OpenAI"));

    const idInput = screen.getByPlaceholderText(
      "models.quickAddModelIdPlaceholder",
    );
    await userEvent.type(idInput, "new-model");

    fireEvent.click(screen.getByText("models.quickAddAddModel"));

    await waitFor(() => {
      expect(api.addModel).toHaveBeenCalled();
      expect(onSaved).not.toHaveBeenCalled();
    });
  });
});
