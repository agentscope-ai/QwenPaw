import type { ProviderInfo } from "../../../../../api/types";
import { LocalModelManageModal } from "./LocalModelManageModal";
import { RemoteModelManageModal } from "./RemoteModelManageModal";

interface ModelManageModalProps {
  activeModels?: import("@/api/types").ActiveModelsInfo | null;
  provider: ProviderInfo;
  open: boolean;
  onClose: () => void;
  onSaved: () => void;
  onProviderUpdated?: (provider: ProviderInfo) => void;
}

export function ModelManageModal({
  provider,
  activeModels,
  open,
  onClose,
  onSaved,
  onProviderUpdated,
}: ModelManageModalProps) {
  // Route to the appropriate specialized modal based on provider type
  if (provider.id === "qwenpaw-local") {
    return (
      <LocalModelManageModal
        provider={provider}
        open={open}
        onClose={onClose}
        onSaved={onSaved}
      />
    );
  }

  return (
    <RemoteModelManageModal
      {...(activeModels ? { activeModels } : {})}
      key={provider.id}
      provider={provider}
      open={open}
      onClose={onClose}
      onSaved={onSaved}
      onProviderUpdated={onProviderUpdated}
    />
  );
}
