import {
  AccessControlDrawer,
  type AccessControlDrawerProps,
} from "./AccessControlDrawer";
export function PendingApprovalsDrawer(props: AccessControlDrawerProps) {
  return <AccessControlDrawer {...props} initialPending />;
}
