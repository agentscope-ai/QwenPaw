import { invoke } from "@tauri-apps/api/core";
import { isTauriRuntime } from "./backendRuntime";

export async function tryOpenPawLive(appId: string): Promise<boolean> {
  if (appId !== "pawlive" || !isTauriRuntime() || !/mac/i.test(navigator.platform)) {
    return false;
  }
  await invoke("open_pawlive");
  return true;
}
