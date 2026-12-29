import { CopyableValue } from "@/components/interaction/CopyableValue";
import detail from "@/components/interaction/RecordDetail.module.less";
import { useRef, useState } from "react";
import { Button, Dropdown, Popover } from "antd";
import { Ellipsis, Info, Settings, Trash2 } from "lucide-react";
import { useTranslation } from "react-i18next";
import type { PluginInfo } from "@/api/modules/plugin";
import { CommunityFeedback } from "@/components/CommunityFeedback";
import { DetailDescription } from "@/components/interaction/DetailDescription";
import BottomSheet from "@/components/interaction/BottomSheet";
import { useIsMobile } from "@/hooks/useIsMobile";
import styles from "../index.module.less";

export function PluginMore({
  plugin,
  onConfigure,
  updatePending,
  uninstallingId,
  onUninstall,
}: {
  plugin: PluginInfo;
  onConfigure?: (() => void) | null;
  updatePending?: boolean;
  uninstallingId: string | null;
  onUninstall: (plugin: PluginInfo) => void;
}) {
  const { t } = useTranslation();
  const trigger = useRef<HTMLButtonElement>(null);
  const panel = useRef<HTMLDivElement>(null);
  const [details, setDetails] = useState(false);
  const [open, setOpen] = useState(false);
  const busy = uninstallingId !== null;
  const compact = useIsMobile();
  const restore = () => trigger.current?.focus({ preventScroll: true });
  const content = details && (
    <div className={detail.body}>
      {plugin.description?.trim() && (
        <DetailDescription>{plugin.description}</DetailDescription>
      )}
      <dl>
        <div>
          <dt>{t("pluginManager.type")}</dt>
          <dd>
            {t("pluginManager.types." + (plugin.plugin_type || "general"), {
              defaultValue: plugin.plugin_type || "General",
            })}
          </dd>
        </div>
        {plugin.version && (
          <div>
            <dt>{t("pluginManager.version")}</dt>
            <dd>{plugin.version}</dd>
          </div>
        )}
        {plugin.author && (
          <div>
            <dt>{t("pluginManager.author")}</dt>
            <dd>{plugin.author}</dd>
          </div>
        )}
      </dl>
      <dl>
        <div>
          <dt>ID</dt>
          <dd>
            <CopyableValue value={plugin.id} label="ID" />
          </dd>
        </div>
      </dl>
      <CommunityFeedback
        origin={plugin.installation_origin}
        installedPluginId={plugin.id}
        installedVersion={plugin.version}
        resourceName={plugin.name}
        variant="inline"
      />
    </div>
  );
  const more = (
    <Dropdown
      trigger={["click"]}
      autoFocus
      destroyOnHidden
      open={open && !busy}
      onOpenChange={(visible) => {
        if (visible) setDetails(false);
        setOpen(visible);
      }}
      menu={{
        "aria-label": plugin.id,
        items: [
          {
            key: "details",
            label: t("pluginManager.marketDetails"),
            icon: <Info size={15} />,
          },
          ...(onConfigure
            ? [
                {
                  key: "configure",
                  label: t("common.configure"),
                  icon: <Settings size={15} />,
                },
              ]
            : []),
          {
            key: "remove",
            label: t("pluginManager.uninstall"),
            danger: true,
            disabled: busy || updatePending,
            icon: <Trash2 size={15} />,
          },
        ],
        onClick: ({ key, domEvent }) => {
          // Enter must not also activate the newly focused sheet control.
          if (domEvent.type === "keydown") domEvent.preventDefault();
          setOpen(false);
          if (key === "details") {
            setDetails(true);
          } else if (key === "configure") {
            onConfigure?.();
          } else if (key === "remove" && !busy && !updatePending) {
            restore();
            onUninstall(plugin);
          }
        },
      }}
    >
      <Button
        ref={trigger}
        className={styles.moreButton}
        data-plugin-anchor={plugin.id}
        onKeyDown={(event) => {
          if (details && event.key === "Escape") {
            event.stopPropagation();
            setDetails(false);
          }
        }}
        type="text"
        icon={<Ellipsis size={17} />}
        aria-label={`${t("models.moreActions")} · ${plugin.name} · ${
          plugin.id
        }`}
        aria-haspopup="menu"
        aria-expanded={open && !busy}
        loading={uninstallingId === plugin.id}
        disabled={busy && uninstallingId !== plugin.id}
      />
    </Dropdown>
  );
  if (compact) {
    return (
      <>
        {more}
        {details && (
          <BottomSheet
            open
            title={plugin.name}
            onOpenChange={setDetails}
            onCloseFocus={restore}
          >
            {content}
          </BottomSheet>
        )}
      </>
    );
  }

  // The menu item unmounts on selection. Anchor to the persistent button.
  return (
    <Popover
      trigger="click"
      placement="topRight"
      destroyOnHidden
      open={details}
      afterOpenChange={(visible) => {
        if (visible) panel.current?.focus({ preventScroll: true });
      }}
      onOpenChange={(visible) => {
        if (!visible) setDetails(false);
      }}
      content={
        details && (
          <div
            role="dialog"
            aria-label={plugin.name}
            tabIndex={-1}
            ref={panel}
            className={styles.popover}
            onKeyDown={(event) => {
              if (event.key === "Escape" && !event.defaultPrevented) {
                event.stopPropagation();
                setDetails(false);
                restore();
              }
            }}
          >
            <strong>{plugin.name}</strong>
            {content}
          </div>
        )
      }
    >
      <span className={styles.anchor}>{more}</span>
    </Popover>
  );
}
