import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { Button, Dropdown } from "antd";
import { ChevronDown } from "lucide-react";
import { useTranslation } from "react-i18next";
import type { ToolInfo } from "@/api/modules/tools";
import { SharedModal } from "@/components/interaction/SharedModal";
import styles from "./ToolsBatchActions.module.less";

interface ToolsBatchActionsProps {
  tools: ToolInfo[];
  visibleTools: ToolInfo[];
  agentId: string;
  agentName: string;
  disabled: boolean;
  label: (tool: ToolInfo) => string;
  onConfirm: (enabled: boolean, names: string[]) => void;
}

interface BatchSnapshot {
  agentId: string;
  enabled: boolean;
  names: string[];
}

export function ToolsBatchActions({
  tools,
  visibleTools,
  agentId,
  agentName,
  disabled,
  label,
  onConfirm,
}: ToolsBatchActionsProps) {
  const { t } = useTranslation();
  const [menuOpen, setMenuOpen] = useState(false);
  const [snapshot, setSnapshot] = useState<BatchSnapshot>();
  const trigger = useRef<HTMLButtonElement>(null);
  const cancel = useRef<HTMLButtonElement>(null);
  const activeSnapshot = useRef<BatchSnapshot>();
  const targets = useMemo(
    () => ({
      enable: tools.filter((tool) => !tool.enabled),
      disable: tools.filter((tool) => tool.enabled),
    }),
    [tools],
  );
  const blocked = disabled || tools.length === 0;
  const currentTargets = snapshot?.enabled ? targets.enable : targets.disable;
  const currentNames = new Set(currentTargets.map((tool) => tool.name));
  const valid =
    !!snapshot &&
    !blocked &&
    snapshot.agentId === agentId &&
    snapshot.names.length === currentNames.size &&
    snapshot.names.every((name) => currentNames.has(name));

  // SharedModal keeps the old buttons mounted while the dialog exits.
  useLayoutEffect(() => {
    activeSnapshot.current = valid ? snapshot : undefined;
  }, [snapshot, valid]);

  useEffect(() => {
    if (blocked) {
      if (menuOpen) trigger.current?.focus({ preventScroll: true });
      setMenuOpen(false);
    }
    if (!valid) setSnapshot(undefined);
  }, [blocked, menuOpen, valid]);

  const openConfirmation = (key: "enable" | "disable") => {
    if (blocked || snapshot || targets[key].length === 0) return;

    setMenuOpen(false);
    setSnapshot({
      agentId,
      enabled: key === "enable",
      names: targets[key].map((tool) => tool.name),
    });
  };

  const closeConfirmation = () => {
    activeSnapshot.current = undefined;
    setSnapshot(undefined);
  };

  const confirm = () => {
    if (!snapshot || activeSnapshot.current !== snapshot) return;

    closeConfirmation();
    onConfirm(snapshot.enabled, snapshot.names);
  };

  const visibleNames = new Set(visibleTools.map((tool) => tool.name));
  const matching = currentTargets.filter((tool) => visibleNames.has(tool.name));
  const hidden = currentTargets.filter((tool) => !visibleNames.has(tool.name));
  const needsConfig =
    snapshot?.enabled &&
    currentTargets.some(
      (tool) =>
        tool.requires_config && !Object.keys(tool.config_values ?? {}).length,
    );
  const count = snapshot?.names.length ?? 0;
  const action = snapshot?.enabled ? "Enable" : "Disable";

  return (
    <>
      <Dropdown
        trigger={["click"]}
        placement="bottomRight"
        autoFocus
        transitionName=""
        destroyOnHidden
        open={menuOpen && !blocked}
        onOpenChange={(open) => setMenuOpen(open && !blocked && !snapshot)}
        menu={{
          className: styles.menu,
          "aria-label": t("tools.batchManage"),
          items: [
            {
              type: "group",
              label: (
                <span className={styles.scope}>
                  {t("tools.batchMenuScope", {
                    agent: agentName,
                    count: tools.length,
                  })}
                </span>
              ),
              children: (["enable", "disable"] as const).map((key) => ({
                key,
                danger: key === "disable",
                disabled: targets[key].length === 0,
                onKeyDown: (event: React.KeyboardEvent) => {
                  // rc-menu activates Enter itself. Its native default can
                  // otherwise click Cancel as focus moves to the dialog.
                  if (event.key === "Enter" || event.key === " ") {
                    event.preventDefault();
                    if (event.key === " " && !event.repeat)
                      openConfirmation(key);
                  }
                },
                onClick: () => openConfirmation(key),
                label: (
                  <span
                    className={styles.menuItem}
                    data-danger={key === "disable" && targets[key].length > 0}
                  >
                    {t(
                      key === "enable" ? "tools.enableAll" : "tools.disableAll",
                    )}{" "}
                    <span>
                      {t("tools.batchItemCount", {
                        count: targets[key].length,
                      })}
                    </span>
                  </span>
                ),
              })),
            },
          ],
        }}
      >
        <Button
          ref={trigger}
          data-press
          className={styles.trigger}
          aria-haspopup="menu"
          aria-expanded={menuOpen && !blocked}
          aria-disabled={blocked}
          onKeyDown={(event) => {
            if (event.key === "ArrowDown" && !blocked && !snapshot) {
              event.preventDefault();
              setMenuOpen(true);
            }
          }}
        >
          {t("tools.batchManage")}
          <ChevronDown size={14} aria-hidden />
        </Button>
      </Dropdown>
      <SharedModal
        open={valid}
        onCancel={closeConfirmation}
        afterOpenChange={(open) => {
          if (open) cancel.current?.focus({ preventScroll: true });
        }}
        afterClose={() => trigger.current?.focus({ preventScroll: true })}
        focusTriggerAfterClose={false}
        closable={false}
        maskClosable={false}
        width="min(420px, var(--app-overlay-modal-width))"
        title={t(`tools.batch${action}Title`, { count })}
        footer={
          <div className={styles.footer}>
            <Button ref={cancel} autoFocus onClick={closeConfirmation}>
              {t("common.cancel")}
            </Button>
            <Button
              type="primary"
              className={snapshot?.enabled ? styles.enable : styles.disable}
              danger={!snapshot?.enabled}
              onClick={confirm}
            >
              {t(`tools.batch${action}Action`, { count })}
            </Button>
          </div>
        }
        className={styles.dialog}
      >
        <div className={styles.summary}>
          <p>
            {t("tools.batchConfirmScope", { agent: agentName })}
            {hidden.length > 0 && (
              <>
                {" "}
                <strong>
                  {t("tools.batchHidden", { count: hidden.length })}
                </strong>
              </>
            )}
          </p>
          <p>{t(`tools.batch${action}Effect`)}</p>
          {needsConfig && <p>{t("tools.batchNeedsConfig")}</p>}
        </div>
        <details key={snapshot?.enabled ? "enable" : "disable"}>
          <summary className={styles.disclosure}>
            {t("tools.batchReview", { count })}
          </summary>
          <div
            className={styles.targetList}
            role="region"
            aria-label={t("tools.batchReview", { count })}
            tabIndex={0}
          >
            {[
              { key: "batchMatching", members: matching },
              { key: "batchOutside", members: hidden },
            ].map(({ key, members }) =>
              members.length > 0 ? (
                <section key={key} className={styles.group}>
                  <h3>{t(`tools.${key}`, { count: members.length })}</h3>
                  <ul>
                    {members.map((tool) => (
                      <li key={tool.name}>{label(tool)}</li>
                    ))}
                  </ul>
                </section>
              ) : null,
            )}
          </div>
        </details>
      </SharedModal>
    </>
  );
}
