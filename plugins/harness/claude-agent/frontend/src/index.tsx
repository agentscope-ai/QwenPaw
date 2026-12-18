import { getHost } from "@qwenpaw/plugin-sdk";
import { Settings } from "./Settings";
getHost().harnesses.register("qwenpaw-harness-claude-agent", {
  backendId: "claude-agent",
  SettingsComponent: Settings,
});
