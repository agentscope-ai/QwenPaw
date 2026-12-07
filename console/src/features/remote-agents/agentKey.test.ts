import { describe, expect, it, vi } from "vitest";
import {
  isRemoteRoute,
  noteRemoteResponse,
  parseRemoteAgentKey,
  REMOTE_SERVICE_ERROR_EVENT,
  remoteAgentKey,
  remoteChatBody,
  remoteProxyPath,
} from "./agentKey";

describe("remote agent keys", () => {
  it("round-trips service and original agent id", () => {
    const key = remoteAgentKey("devbox-8088", "default");
    expect(key).toBe("remote:devbox-8088:default");
    expect(parseRemoteAgentKey(key)).toEqual({
      serviceId: "devbox-8088",
      agentId: "default",
    });
  });

  it("keeps local ids and malformed keys local", () => {
    for (const key of ["default", "abc123", "remote:", "remote:svc:", null]) {
      expect(parseRemoteAgentKey(key)).toBeNull();
    }
  });

  it("forwards only chat operations", () => {
    expect(isRemoteRoute("POST", "/console/chat?materialized_replay=1")).toBe(
      true,
    );
    expect(isRemoteRoute("post", "/console/chat/stop?chat_id=a")).toBe(true);
    expect(isRemoteRoute("GET", "/chats?archived=false")).toBe(true);
    expect(isRemoteRoute("GET", "/files/preview/tmp/a.png")).toBe(true);
    expect(isRemoteRoute("GET", "/agents")).toBe(false);
    expect(isRemoteRoute("PUT", "/models/active")).toBe(false);
  });

  it("builds the local forwarding path", () => {
    expect(remoteProxyPath("devbox-8088", "/chats")).toBe(
      "/remote-agents/services/devbox-8088/proxy/chats",
    );
  });
});

describe("remote chat turns", () => {
  it("sends the original agent id and keeps local paths here", () => {
    const body = JSON.stringify({
      session_id: "s1",
      request_context: {
        agent_id: "remote:devbox-8088:default",
        session_project_dirs: [{ path: "/home/me/project" }],
        session_project_dir: "/home/me/project",
        user_id: "u",
      },
    });
    const sent = JSON.parse(
      remoteChatBody("/console/chat?materialized_replay=1", body, "default"),
    );
    expect(sent).toEqual({
      session_id: "s1",
      request_context: { agent_id: "default", user_id: "u" },
    });
  });

  it("leaves other calls and non-JSON bodies untouched", () => {
    const body = JSON.stringify({ request_context: { agent_id: "x" } });
    expect(remoteChatBody("/chats/c1", body, "default")).toBe(body);
    expect(remoteChatBody("/console/chat", "not json", "default")).toBe(
      "not json",
    );
    const form = new FormData();
    expect(remoteChatBody("/console/chat", form, "default")).toBe(form);
  });

  it("reports why a forwarded call found its service unavailable", async () => {
    const listener = vi.fn();
    window.addEventListener(REMOTE_SERVICE_ERROR_EVENT, listener);
    noteRemoteResponse(
      "devbox-8088",
      new Response(
        JSON.stringify({ code: "ssh_disconnected", detail: "closed" }),
        { status: 502 },
      ),
    );
    noteRemoteResponse("devbox-8088", new Response("{}", { status: 200 }));
    noteRemoteResponse(undefined, new Response("{}", { status: 502 }));
    await vi.waitFor(() => expect(listener).toHaveBeenCalledTimes(1));
    expect((listener.mock.calls[0][0] as CustomEvent).detail).toEqual({
      serviceId: "devbox-8088",
      code: "ssh_disconnected",
      message: "closed",
    });
    window.removeEventListener(REMOTE_SERVICE_ERROR_EVENT, listener);
  });
});
