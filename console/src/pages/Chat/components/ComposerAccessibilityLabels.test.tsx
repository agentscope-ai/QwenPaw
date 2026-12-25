// @vitest-environment jsdom
import { render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import ComposerAccessibilityLabels from "./ComposerAccessibilityLabels";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string) =>
      ({
        "chat.composer.send": "Send message",
        "chat.composer.stop": "Stop generating",
        "chat.speech.startRecording": "Start voice recording",
        "chat.speech.stopRecording": "Stop recording",
      })[key] ?? key,
  }),
}));

function Harness({ showMarker = true }: { showMarker?: boolean }) {
  return (
    <div className="shell qwenpaw-chat-anywhere-layout layout-extra">
      <div className="qwenpaw-chat-anywhere-layout-right right-extra">
        <div className="qwenpaw-chat-anywhere-layout-right-header header-extra">
          {showMarker ? <ComposerAccessibilityLabels /> : null}
        </div>
        <div className="qwenpaw-chat-anywhere-chat-sender sender-shell-extra">
          <div className="qwenpaw-sender sender-extra">
            <div className="qwenpaw-sender-prefix prefix-extra">
              <button
                type="button"
                className="qwenpaw-sender-actions-btn spark-button"
              >
                <svg aria-label="spark-mic-line" />
              </button>
            </div>
            <div className="qwenpaw-sender-actions-list actions-extra">
              <button type="button" className="attachment-action">
                Attach file
              </button>
              <button
                type="button"
                className="qwenpaw-sender-actions-btn spark-button"
              >
                <svg aria-label="arrow-up" />
              </button>
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}

describe("ComposerAccessibilityLabels", () => {
  it("labels SDK microphone and send actions in the real multi-class layout", async () => {
    render(<Harness />);
    const microphone = screen.getByRole("button", {
      name: "Start voice recording",
    });
    const attachment = screen.getByRole("button", { name: "Attach file" });
    const send = screen.getByRole("button", { name: "Send message" });
    expect(microphone).not.toHaveAttribute("data-qwenpaw-composer-submit");
    expect(attachment).not.toHaveAttribute("data-qwenpaw-composer-submit");
    expect(send).toHaveAttribute("data-qwenpaw-composer-submit", "true");

    const loading = send.cloneNode(false) as HTMLButtonElement;
    loading.classList.add("qwenpaw-sender-actions-btn-loading-button");
    send.replaceWith(loading);
    await waitFor(() =>
      expect(loading).toHaveAttribute("aria-label", "Stop generating"),
    );
    expect(
      screen.getByRole("button", { name: "Start voice recording" }),
    ).toBeTruthy();
    const stop = screen.getByRole("button", { name: "Stop generating" });
    expect(stop).toHaveAttribute("data-qwenpaw-composer-submit", "true");
    stop.replaceWith(send);
    await waitFor(() =>
      expect(send).toHaveAttribute("aria-label", "Send message"),
    );
    expect(microphone).not.toHaveAttribute("data-qwenpaw-composer-submit");
    expect(attachment).not.toHaveAttribute("data-qwenpaw-composer-submit");
  });

  it("labels replaced SDK actions and disconnects its local observer", async () => {
    const view = render(<Harness />);
    const actions = view.container.querySelector<HTMLElement>(
      ".qwenpaw-sender-actions-list",
    )!;
    actions.innerHTML = `
      <button class="spark-button qwenpaw-sender-actions-btn" type="button">
        <svg aria-label="arrow-up"></svg>
      </button>
    `;

    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Send message" })).toBeTruthy(),
    );

    view.rerender(<Harness showMarker={false} />);
    actions.innerHTML = `
      <button class="qwenpaw-sender-actions-btn spark-button" type="button">
        <svg aria-label="arrow-up"></svg>
      </button>
    `;
    await Promise.resolve();
    expect(actions.querySelector("button")).not.toHaveAttribute("aria-label");
  });
});
