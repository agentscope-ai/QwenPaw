import { ModelPickerPopover } from "./ModelPickerPopover";
import { ProviderIcon } from "../../Settings/Models/components/ProviderIconComponent";
import { lazy, Suspense, useState } from "react";
import { Button, Spin } from "antd";
import { ChevronRight } from "lucide-react";
import type { ModelSlotConfig, ModelType } from "@/api/types";
import styles from "./index.module.less";
import type { ProviderCatalog } from "./useEligibleProviders";
const ModelSelector = lazy(() => import("./index"));
export function ModelChoice({
  value,
  modelType = "chat",
  ariaLabel,
  label,
  resetOption,
  onChange,
  disabled,
  open: controlledOpen,
  onOpenChange,
  providerCatalog,
}: {
  modelType?: ModelType;
  ariaLabel?: string;
  value?: ModelSlotConfig | null;
  label: string;
  resetOption?: { label: string; onReset: () => void };
  onChange: (value: ModelSlotConfig) => void;
  disabled?: boolean;
  open?: boolean;
  onOpenChange?: (open: boolean) => void;
  providerCatalog?: ProviderCatalog;
}) {
  const [localOpen, setLocalOpen] = useState(false);
  const [openSession, setOpenSession] = useState(0);
  const open = controlledOpen ?? localOpen;
  const setOpen = (next: boolean) => {
    // Every open remounts the picker so it re-reads the shared catalog instead
    // of relying on the popover to unmount its content. Its search text and
    // expanded sections are transient, so a fresh instance is intended.
    if (next && !open) setOpenSession((session) => session + 1);
    setLocalOpen(next);
    onOpenChange?.(next);
  };
  return (
    <ModelPickerPopover
      open={open}
      onOpenChange={(next) => !disabled && setOpen(next)}
      content={
        <>
          {open && resetOption && (
            <Button
              type="text"
              block
              style={{ textAlign: "left" }}
              onClick={() => {
                resetOption.onReset();
                setOpen(false);
              }}
            >
              {resetOption.label}
            </Button>
          )}
          {open && (
            <Suspense fallback={<Spin />}>
              <ModelSelector
                key={openSession}
                providerCatalog={providerCatalog}
                embedded
                modelType={modelType}
                selectedSlot={value}
                onPick={(provider_id, model) => {
                  onChange({ provider_id, model });
                  setOpen(false);
                }}
              />
            </Suspense>
          )}
        </>
      }
    >
      <button
        aria-label={ariaLabel}
        type="button"
        className={styles.modelChoiceButton}
        disabled={disabled}
        aria-expanded={open}
      >
        {value && <ProviderIcon providerId={value.provider_id} size={16} />}
        <span title={label}>{label}</span>
        <ChevronRight size={15} />
      </button>
    </ModelPickerPopover>
  );
}
