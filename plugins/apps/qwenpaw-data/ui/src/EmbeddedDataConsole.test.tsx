import { create } from "react-test-renderer";
import { afterEach, expect, it, vi } from "vitest";
import { EmbeddedDataConsole } from "./EmbeddedDataConsole";

afterEach(() => vi.unstubAllGlobals());

it.each(["", "/tenant/api"])(
  "checks and opens the same Data console under '%s' with the session intact",
  async (mount) => {
    const index = `${mount}/api/frontend_plugin/qwenpaw-data/files/ui/dist/data-console/index.html`;
    const route = "/console?session_id=session%2Fone";
    const host = { getApiUrl: (path: string) => `${mount}/api${path}` };
    vi.stubGlobal("window", mount ? { QwenPaw: { host } } : {});
    const fetch = vi.fn().mockResolvedValue(new Response(null));
    vi.stubGlobal("fetch", fetch);

    const view = create(<EmbeddedDataConsole route={route} active />);
    try {
      const frame = await vi.waitFor(() => view.root.findByType("iframe"));
      expect(fetch.mock.calls[0][0]).toBe(index);
      expect(frame.props.src).toBe(`${index}#${route}`);
    } finally {
      view.unmount();
    }
  },
);
