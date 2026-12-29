import type { MCPClientOAuthStatus } from "@/api/types";

// Zero means unknown. The server can already return authorized=false
// for a past deadline, so the authorization flag cannot gate this notice.
export function isOAuthExpired(status?: MCPClientOAuthStatus | null) {
  return (
    !!status && status.expires_at > 0 && status.expires_at < Date.now() / 1000
  );
}
