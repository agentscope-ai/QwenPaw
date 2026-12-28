import { beforeEach, describe, expect, it, vi } from "vitest";
import { act, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import React from "react";

import { renderWithProviders } from "@/test/common_setup";

const confirmDiscard = vi.hoisted(() => vi.fn());

const apiMocks = vi.hoisted(() => ({
  createCustomProvider: vi.fn(),
}));

vi.mock("../../../../../api", () => ({
  default: apiMocks,
}));

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string) => key,
    i18n: { changeLanguage: vi.fn(), language: "en" },
  }),
}));

const messageMocks = vi.hoisted(() => ({
  success: vi.fn(),
  error: vi.fn(),
  warning: vi.fn(),
  info: vi.fn(),
}));

vi.mock("../../../../../hooks/useAppMessage", () => ({
  useAppMessage: () => ({ message: messageMocks }),
}));

vi.mock("@agentscope-ai/design", async (importOriginal) => {
  const antd = await import("antd");
  const original = (await importOriginal()) as Record<string, unknown>;
  const modalLike = ({ children, footer, title }: Record<string, unknown>) =>
    React.createElement(
      "div",
      { role: "dialog" },
      title ? React.createElement("div", null, title as React.ReactNode) : null,
      children as React.ReactNode,
      footer
        ? React.createElement("div", null, footer as React.ReactNode)
        : null,
    );

  return {
    ...original,
    Button: antd.Button,
    Form: antd.Form,
    Input: antd.Input,
    Select: antd.Select,
    Modal: Object.assign(modalLike, { confirm: confirmDiscard }),
  };
});

import { CustomProviderModal } from "./CustomProviderModal";

function renderModal(onSaved = vi.fn().mockResolvedValue(undefined)) {
  const onClose = vi.fn();
  renderWithProviders(
    <CustomProviderModal open onClose={onClose} onSaved={onSaved} />,
  );
  return { onClose, onSaved };
}

async function fillConnectionForm(user: ReturnType<typeof userEvent.setup>) {
  await user.type(
    screen.getByPlaceholderText("models.providerIdPlaceholder"),
    "team-api",
  );
  await user.type(
    screen.getByPlaceholderText("models.providerNamePlaceholder"),
    "Team API",
  );
  await user.type(
    screen.getByPlaceholderText("models.defaultBaseUrlPlaceholder"),
    "https://api.example.com/v1",
  );
  await user.type(
    screen.getByPlaceholderText("models.enterApiKeyOptional"),
    "sk-secret",
  );
}

describe("CustomProviderModal", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    apiMocks.createCustomProvider.mockResolvedValue({ id: "team-api" });
  });

  it("warns only while a draft is dirty without navigation support", async () => {
    vi.stubGlobal("navigation", undefined);
    try {
      const user = userEvent.setup();
      renderModal();
      const name = screen.getByPlaceholderText(
        "models.providerNamePlaceholder",
      );
      const hint = () => screen.queryByText("models.draftBackWarning");
      expect(hint()).toBeNull();
      await user.type(name, "A");
      expect(hint()).toBeVisible();
      await user.clear(name);
      expect(hint()).toBeNull();
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("protects only a changed draft on history traversal", async () => {
    const user = userEvent.setup();
    const traverseTo = vi.fn();
    const navigation = Object.assign(new EventTarget(), { traverseTo });
    const back = () =>
      navigation.dispatchEvent(
        Object.assign(new Event("navigate", { cancelable: true }), {
          navigationType: "traverse",
          destination: { sameDocument: true, key: "previous" },
        }),
      );
    vi.stubGlobal("navigation", navigation);
    try {
      const { onClose } = renderModal();
      expect(back()).toBe(true);
      const name = screen.getByPlaceholderText(
        "models.providerNamePlaceholder",
      );
      await user.type(name, "Atlas");
      expect(back()).toBe(false);
      expect(confirmDiscard).toHaveBeenCalledOnce();
      act(() => confirmDiscard.mock.calls[0][0].onCancel());
      expect(name).toHaveValue("Atlas");
      expect(onClose).not.toHaveBeenCalled();
      expect(traverseTo).not.toHaveBeenCalled();
      await user.clear(name);
      expect(back()).toBe(true);
      await user.type(name, "Atlas");
      expect(back()).toBe(false);
      act(() => confirmDiscard.mock.calls[1][0].onOk());
      // A same-page entry keeps the parent mounted after traversal.
      expect(onClose).toHaveBeenCalledOnce();
      expect(traverseTo).toHaveBeenCalledOnce();
      expect(traverseTo).toHaveBeenCalledWith("previous");
      expect(apiMocks.createCustomProvider).not.toHaveBeenCalled();
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("locks the submitted values until the request settles and allows correction on failure", async () => {
    const user = userEvent.setup();
    let reject!: (error: Error) => void;
    apiMocks.createCustomProvider.mockImplementationOnce(
      () =>
        new Promise((_, fail) => {
          reject = fail;
        }),
    );
    const { onClose, onSaved } = renderModal();
    await fillConnectionForm(user);
    const save = screen.getByText("models.save");
    await user.click(save);
    await waitFor(() =>
      expect(apiMocks.createCustomProvider).toHaveBeenCalledOnce(),
    );
    const name = screen.getByPlaceholderText("models.providerNamePlaceholder");
    for (const field of [
      name,
      screen.getByPlaceholderText("models.providerIdPlaceholder"),
      screen.getByPlaceholderText("models.defaultBaseUrlPlaceholder"),
      screen.getByPlaceholderText("models.enterApiKeyOptional"),
      screen.getByRole("combobox"),
    ])
      expect(field).toBeDisabled();
    await user.type(name, " edited");
    expect(name).toHaveValue("Team API");
    act(() => save.click());
    expect(apiMocks.createCustomProvider).toHaveBeenCalledOnce();
    await act(async () =>
      reject(new Error('Rejected - {"detail":"Rejected"}')),
    );
    expect(messageMocks.error).toHaveBeenCalledExactlyOnceWith(
      "models.providerCreateFailed",
    );
    expect(onClose).not.toHaveBeenCalled();
    expect(onSaved).not.toHaveBeenCalled();
    expect(name).toBeEnabled();
    expect(name).toHaveValue("Team API");
    await user.type(name, " corrected");
    await user.click(save);
    await waitFor(() => expect(onClose).toHaveBeenCalledOnce());
    expect(onSaved).toHaveBeenCalledOnce();
    expect(apiMocks.createCustomProvider).toHaveBeenCalledTimes(2);
    expect(apiMocks.createCustomProvider).toHaveBeenLastCalledWith(
      expect.objectContaining({ name: "Team API corrected" }),
    );
  });

  it("creates a provider with its connection configuration", async () => {
    const user = userEvent.setup();
    const { onClose, onSaved } = renderModal();
    await fillConnectionForm(user);

    await user.click(screen.getByText("models.save"));

    await waitFor(() =>
      expect(apiMocks.createCustomProvider).toHaveBeenCalledWith({
        id: "team-api",
        name: "Team API",
        default_base_url: "https://api.example.com/v1",
        api_key: "sk-secret",
        chat_model: "OpenAIChatModel",
      }),
    );
    expect(onSaved).toHaveBeenCalledOnce();
    expect(onClose).toHaveBeenCalledOnce();
  });
});
