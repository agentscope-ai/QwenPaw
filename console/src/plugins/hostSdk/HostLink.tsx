import { Link } from "react-router-dom";
import type { HostLinkProps } from "../types/qwenpaw";

/** Link to a Console page through the router that the plugin renders in. */
export function HostLink({ to, children }: HostLinkProps) {
  return <Link to={to}>{children}</Link>;
}
