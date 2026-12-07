import { getHost } from "@qwenpaw/plugin-sdk";
import { Settings } from "./Settings";
getHost().harnesses.register("qwenpaw-harness-claude-code", {
  backendId: "claude-code",
  SettingsComponent: Settings,
});
