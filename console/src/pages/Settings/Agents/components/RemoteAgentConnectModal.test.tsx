import { act, fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import {
  remoteAgentsApi,
  type RemoteService,
} from "@/api/modules/remoteAgents";
import { RemoteAgentConnectModal } from "./RemoteAgentConnectModal";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));

it("releases a connection that finishes after its dialog was closed", async () => {
  vi.spyOn(remoteAgentsApi, "sshHosts").mockResolvedValue({ hosts: [] });
  let finish!: (service: RemoteService) => void;
  const connect = vi.spyOn(remoteAgentsApi, "connect").mockImplementation(
    () =>
      new Promise<RemoteService>((resolve) => {
        finish = resolve;
      }),
  );
  const list = vi.spyOn(remoteAgentsApi, "listRemoteAgents");
  const release = vi
    .spyOn(remoteAgentsApi, "releaseService")
    .mockResolvedValue({
      services: [],
      agents: [],
    });
  const props = {
    agents: [],
    capability: { available: true },
    prefill: { host: "devbox", port: 8088 },
    onAdded: vi.fn(),
    onClose: vi.fn(),
  };
  const { rerender } = render(<RemoteAgentConnectModal {...props} open />);
  fireEvent.click(
    screen.getByRole("button", { name: "remoteAgents.connectAction" }),
  );
  expect(connect).toHaveBeenCalledWith("devbox", 8088);
  rerender(<RemoteAgentConnectModal {...props} open={false} />);
  await act(async () => {
    finish({ id: "fixture", host: "devbox", port: 8088, state: "ready" });
  });
  expect(release).toHaveBeenCalledWith("fixture");
  expect(list).not.toHaveBeenCalled();
});
