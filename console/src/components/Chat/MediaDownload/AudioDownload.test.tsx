import { render, screen } from "@testing-library/react";
import { it, expect, vi } from "vitest";
import { AudioDownload } from "./AudioDownload";

vi.mock("@agentscope-ai/chat", () => {
  throw new Error("Shared downloads must not load the legacy SDK");
});

it("keeps the download action available without the SDK player", () => {
  const view = render(
    <AudioDownload url="/example.wav">
      <audio controls src="/example.wav" />
    </AudioDownload>,
  );
  expect(view.container.querySelector("audio")).toHaveAttribute("controls");
  expect(screen.getByRole("button")).toBeEnabled();
});
