import { useCallback } from "react";
import { message } from "antd";
import { tryOpenPawLive } from "../tauri/openPawLive";
import { resolveAppDef } from "./osAppRegistry";
import { useOsWindows } from "./osWindowStore";

/** Open an app through the shared desktop launcher entry point. */
export function useOsAppLauncher(): (routeId: string) => Promise<boolean> {
  return useCallback(async (routeId: string) => {
    if (resolveAppDef(routeId)?.source === "pawlive") {
      try {
        if (await tryOpenPawLive("pawlive")) return true;
      } catch (error) {
        message.error(String(error));
        return false;
      }
    }
    useOsWindows.getState().open(routeId);
    return true;
  }, []);
}
