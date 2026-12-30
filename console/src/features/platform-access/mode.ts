import type { AuthStatusResponse } from "../../api/modules/auth";
import { isPlatformWebApp } from "../platform-web/client";

export let accessMode: "platform-web" | "hosted" | "local" = isPlatformWebApp
  ? "platform-web"
  : "local";
export let hostedOrigin: string | null = null;

// Called during bootstrap, before mounting any Console account controls.
export function configurePlatformAccess(status: AuthStatusResponse) {
  if (isPlatformWebApp) return;
  if (status.deployment_type === "cloud" && !status.platform_origin)
    throw new Error("Missing hosted Platform origin");
  accessMode = status.deployment_type === "cloud" ? "hosted" : "local";
  hostedOrigin = accessMode === "hosted" ? status.platform_origin! : null;
}
