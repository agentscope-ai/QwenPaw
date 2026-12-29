import { focusSelectionTarget } from "../useSelectionFocus";
import { overlayOpen } from "../../toolbarOverlay";
import { useTranslation } from "react-i18next";
import {
  useId,
  useState,
  useEffect,
  useLayoutEffect,
  useRef,
  type RefObject,
} from "react";
import { SharedModal as Modal } from "@/components/interaction/SharedModal";
import { SelectionReview } from "./SelectionReview";
import { Dropdown, Popover, type MenuProps } from "antd";
import {
  FileText,
  Table2,
  ChartNoAxesColumn,
  Pencil,
  Upload,
  Trash2,
  Globe,
  BookOpen,
  Mail,
  Send,
  MessagesSquare,
  MessageSquareText,
  Blocks,
  Compass,
  ClipboardList,
  Calendar,
  NotebookPen,
  Settings2,
  Check,
  Ellipsis,
  SlidersHorizontal,
  X,
} from "lucide-react";
import {
  getPoolBuiltinStatusLabel,
  isSkillBuiltin,
  normalizeSkillChannels,
} from "@/utils/skill";

import type { PoolSkillSpec, SkillSpec } from "@/api/types";
import { hasCommunityFeedback } from "@/components/CommunityFeedback";
import { PostComposer } from "@/pages/CommunityFeedback/PostComposer";
import type { Collection } from "../skillCollection";
import { SKILL_TAG_FILTER_PREFIX } from "@/constants/skill";
import css from "./CollectionControls.module.less";

type SkillHelpProps =
  | {
      skill: SkillSpec;
      pool?: false;
      owner?: string;
      getChannelName?: (key: string) => string;
    }
  | { skill: PoolSkillSpec; pool: true; packagedVersion?: string };

function SkillDescription({ text }: { text: string }) {
  const { t } = useTranslation();
  const id = useId();
  const content = useRef<HTMLDivElement>(null);
  const [expanded, setExpanded] = useState(false);
  const [long, setLong] = useState(false);
  useLayoutEffect(() => {
    const el = content.current;
    if (!el || expanded) return;
    const measure = () => setLong(el.scrollHeight > el.clientHeight + 1);
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(el);
    return () => observer.disconnect();
  }, [expanded, text]);
  return (
    <>
      <div
        ref={content}
        id={id}
        className={expanded ? undefined : css.shortDescription}
      >
        {text}
      </div>
      {long && (
        <button
          type="button"
          className={css.descriptionToggle}
          aria-expanded={expanded}
          aria-controls={id}
          onClick={() => setExpanded(!expanded)}
        >
          {t(expanded ? "cronJobs.historyCollapse" : "cronJobs.historyExpand")}
        </button>
      )}
    </>
  );
}

export function SkillDetails(props: SkillHelpProps & { close: () => void }) {
  const { t, i18n } = useTranslation();
  const { skill } = props;
  const builtin = isSkillBuiltin(skill.source);
  const date = skill.last_updated && new Date(skill.last_updated);
  const conflict = props.pool && props.skill.sync_status === "conflict";
  const metadata = [
    [t("skills.scope"), props.pool ? t("nav.skillPool") : props.owner],
    [t("skills.source"), t(builtin ? "skills.builtin" : "skills.custom")],
    ...(conflict
      ? [
          [
            t("skillPool.currentVersion"),
            skill.version_text || t("skillPool.unknownVersion"),
          ],
          [
            t("skillPool.sourceVersion"),
            props.packagedVersion || t("skillPool.unknownVersion"),
          ],
        ]
      : [[t("skillPool.version"), skill.version_text]]),
    [
      t("skills.lastUpdated"),
      date && !Number.isNaN(date.getTime())
        ? date.toLocaleString(i18n?.language)
        : undefined,
    ],
    [t("skillPool.tags"), skill.tags?.join(" · ")],
  ];
  const enabledLabel = (enabled?: boolean) =>
    t(enabled ? "common.enabled" : "common.disabled");

  if (props.pool) {
    const { skill } = props;
    metadata.push([t("skillPool.autoSync"), enabledLabel(skill.auto_sync)]);
    if (builtin) {
      metadata.push([
        t("skillPool.builtinAutoUpdate"),
        enabledLabel(skill.auto_update),
      ]);
    }
    if (skill.sync_status && skill.sync_status !== "-") {
      metadata.push([
        t("skillPool.status"),
        getPoolBuiltinStatusLabel(skill.sync_status, t),
      ]);
    }
    if (skill.external && skill.external_path) {
      metadata.push([t("skills.path"), skill.external_path]);
    }
  } else {
    const channels = normalizeSkillChannels(props.skill.channels).map((ch) =>
      ch === "all" ? t("skills.allChannels") : props.getChannelName?.(ch) ?? ch,
    );
    metadata.push(
      [t("skills.statusLabel"), enabledLabel(props.skill.enabled)],
      [t("skills.preload"), enabledLabel(props.skill.preload)],
      [t("skills.channels"), channels.join(", ")],
    );
  }

  return (
    <Modal
      open
      title={skill.name}
      footer={null}
      onCancel={props.close}
      width={480}
    >
      <div className={css.helpContent}>
        <SkillDescription
          key={skill.name}
          text={skill.description || t("skills.noDescription")}
        />
        {props.pool && props.skill.sync_status === "removed" && (
          <p>{t("skillPool.statusRemovedHint")}</p>
        )}
        {conflict && <p>{t("skillPool.keepCopy")}</p>}
        <dl>
          {metadata.map(([label, value]) =>
            value ? (
              <div key={label}>
                <dt>{label}</dt>
                <dd>{value}</dd>
              </div>
            ) : null,
          )}
        </dl>
      </div>
    </Modal>
  );
}
export function Facets({
  c,
  tags,
  selected,
  set,
  focusSearch,
}: {
  focusSearch: () => void;
  c: Collection;
  tags: string[];
  selected: string[];
  set: (v: string[]) => void;
}) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const trigger = useRef<HTMLButtonElement>(null);
  const source = !c.pool && (c.mixed || c.source !== "all");
  const n = selected.length + Number(!c.pool && c.source !== "all");
  const panel = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const frame = requestAnimationFrame(
      () =>
        panel.current
          ?.querySelector<HTMLElement>("button:not(:disabled),input")
          ?.focus({ preventScroll: true }),
    );
    // The non-modal popover stays open when Tab moves outside it.
    const dismiss = (event: KeyboardEvent) => {
      if (
        event.key !== "Escape" ||
        event.defaultPrevented ||
        !panel.current ||
        overlayOpen(panel.current)
      )
        return;
      if (event.isComposing || event.keyCode === 229) {
        event.stopPropagation();
        return;
      }
      event.preventDefault();
      event.stopPropagation();
      setOpen(false);
      trigger.current?.focus({ preventScroll: true });
    };
    document.addEventListener("keydown", dismiss, true);
    return () => {
      cancelAnimationFrame(frame);
      document.removeEventListener("keydown", dismiss, true);
    };
  }, [open]);
  if (!source && !tags.length && !n) return null;
  return (
    <Popover
      open={open}
      onOpenChange={setOpen}
      trigger="click"
      placement="bottomRight"
      content={
        <div ref={panel} className={css.facets}>
          {source && (
            <>
              <strong>{t("skills.source")}</strong>
              {["all", "builtin", "custom"].map((k, i) => (
                <button
                  type="button"
                  key={k}
                  aria-pressed={c.source === k}
                  onClick={() => c.setSource(k)}
                >
                  {t(["common.all", "skills.builtin", "skills.custom"][i])}
                  {c.source === k && <Check size={16} />}
                </button>
              ))}
            </>
          )}
          {tags.length > 0 && <strong>{t("skills.tags")}</strong>}
          {tags.map((tag) => {
            const k = SKILL_TAG_FILTER_PREFIX + tag;
            return (
              <label key={tag}>
                <input
                  type="checkbox"
                  checked={selected.includes(k)}
                  onChange={(e) =>
                    set(
                      e.target.checked
                        ? [...selected, k]
                        : selected.filter((v) => v !== k),
                    )
                  }
                />
                {tag}
              </label>
            );
          })}
          <button
            type="button"
            disabled={!n}
            onClick={() => {
              if (!c.pool) c.setSource("all");
              set([]);
              setOpen(false);
              if ((!c.pool && c.mixed) || tags.length)
                trigger.current?.focus({ preventScroll: true });
              else focusSearch();
            }}
          >
            {t(c.pool ? "common.reset" : "skills.resetFacets")}
          </button>
        </div>
      }
    >
      <button
        ref={trigger}
        type="button"
        className={css.refine}
        aria-label={t(c.pool ? "skills.tags" : "skills.refine")}
        title={t(c.pool ? "skills.tags" : "skills.refine")}
        aria-expanded={open}
        data-active={!!n}
      >
        <SlidersHorizontal size={16} aria-hidden />
      </button>
    </Popover>
  );
}
const glyphs = new Map([
  ["docx", FileText],
  ["xlsx", Table2],
  ["pptx", ChartNoAxesColumn],
  ["pdf", BookOpen],
  ["file_reader", NotebookPen],
  ["browser", Globe],
  ["mailbox", Mail],
  ["channel_message", Send],
  ["chat_with_agent", MessagesSquare],
  ["multi_agent_collaboration", Blocks],
  ["guidance", Compass],
  ["make_plan", ClipboardList],
  ["cron", Calendar],
  ["make-skill", NotebookPen],
  ["dingtalk_channel", Settings2],
  ["QA_source_index", BookOpen],
]);
export function Picker({
  skill,
  active,
  checked,
  toggle,
  open,
}: {
  skill: { name: string; source: string };
  active: boolean;
  checked: boolean;
  toggle: () => void;
  open: () => void;
}) {
  const { t } = useTranslation();
  const Icon =
    (isSkillBuiltin(skill.source) && glyphs.get(skill.name)) || FileText;
  const touch = useRef(false);
  return (
    <button
      type="button"
      role="checkbox"
      aria-label={skill.name}
      data-skill-trigger={skill.name}
      aria-description={t("skills.batchOperation")}
      data-glyph={isSkillBuiltin(skill.source) ? skill.name : undefined}
      aria-checked={checked}
      data-active={active}
      className={css.pick}
      onPointerDown={(e) => {
        touch.current = e.pointerType === "touch";
      }}
      onClick={(e) => {
        e.stopPropagation();
        if (touch.current && !active && e.detail) open();
        else {
          const trigger = e.currentTarget;
          toggle();
          if (!active)
            requestAnimationFrame(
              () => trigger.scrollIntoView?.({ block: "nearest" }),
            );
        }
        touch.current = false;
      }}
    >
      <span aria-hidden="true">
        <Icon size={18} />
      </span>
      <span aria-hidden="true">{checked && <Check size={15} />}</span>
    </button>
  );
}
interface SelectionProps {
  names: Set<string>;
  matches: { name: string }[];
  skills?: { name: string; enabled?: boolean }[];
  append: () => void;
  invert?: () => void;
  drop: () => void;
  close: () => void;
  selectionMenu?: RefObject<HTMLButtonElement>;
  remove: (restoreFocus?: () => void) => Promise<void>;
  transfer: () => void | Promise<void>;
  enable?: (names: string[]) => Promise<void>;
  disable?: (names: string[]) => Promise<void>;
  owner?: string;
}
export function SelectionBar({
  names,
  matches,
  skills,
  append,
  invert,
  drop,
  close,
  remove,
  selectionMenu,
  transfer,
  enable,
  disable,
  owner,
}: SelectionProps) {
  const { t } = useTranslation();
  const visible = new Set(matches.map((s) => s.name));
  const hidden = [...names].filter((n) => !visible.has(n));
  const lastTrigger = useRef<HTMLElement | null>(null);
  const inspectTrigger = useRef<HTMLButtonElement>(null);
  const [inspect, setInspect] = useState<boolean | "closing">(false);
  const localMenu = useRef<HTMLButtonElement>(null);
  const menuTrigger = selectionMenu ?? localMenu;
  const ops = useRef<HTMLDivElement>(null);
  const handoff = useRef<"cancel" | "drop">();
  useLayoutEffect(() => {
    if (inspect || !handoff.current) return;
    const target = handoff.current === "cancel" ? inspectTrigger.current : null;
    handoff.current = undefined;
    const next =
      target ??
      ops.current?.querySelector<HTMLButtonElement>("button:not(:disabled)");
    if (next) focusSelectionTarget(next);
  }, [inspect]);
  const [busy, setBusy] = useState(false);
  const [menu, setMenu] = useState(false);
  const [confirm, setConfirm] = useState("");
  const active = names.size > 0;
  const states = new Map(skills?.map((s) => [s.name, !!s.enabled]));
  const changes = (enabled: boolean) =>
    [...names].filter((n) => states.get(n) === !enabled);
  const targets =
    confirm === "upload" ? [...names] : changes(confirm === "enable");
  const outside = targets.filter((n) => !visible.has(n));
  const reviewKey = JSON.stringify([owner, targets, outside]);
  const snapshot = useRef("");
  const begin = (kind: string) => {
    const items = kind === "upload" ? [...names] : changes(kind === "enable");
    lastTrigger.current =
      kind === "upload"
        ? menuTrigger.current
        : (document.activeElement as HTMLElement);
    snapshot.current = JSON.stringify([
      owner,
      items,
      items.filter((n) => !visible.has(n)),
    ]);
    setConfirm(kind);
  };
  const valid = !!confirm && snapshot.current === reviewKey;
  useEffect(() => {
    if (confirm && !valid) setConfirm("");
  }, [confirm, valid]);

  const title = t("skills.outside", { count: hidden.length });
  const run = async (fn: () => Promise<void>) => {
    if (busy) return;
    setBusy(true);
    try {
      await fn();
    } finally {
      setBusy(false);
    }
  };
  useEffect(() => {
    const esc = (e: KeyboardEvent) => {
      if (
        e.key === "Escape" &&
        !e.defaultPrevented &&
        (!owner || (!e.isComposing && e.keyCode !== 229)) &&
        !busy &&
        !menu &&
        !confirm &&
        !inspect &&
        !overlayOpen(ops.current)
      )
        close();
    };
    document.addEventListener("keydown", esc);
    return () => document.removeEventListener("keydown", esc);
  }, [busy, menu, confirm, inspect, close, owner]);
  const selectAll = {
    key: "all",
    label: t("skills.addMatches"),
    disabled: !matches.some((s) => !names.has(s.name)),
    onClick: append,
  };
  const actions = [
    ...(enable ? [] : [selectAll]),
    ...(invert
      ? [
          {
            key: "invert",
            label: t("skills.invertMatches"),
            disabled: !matches.length,
            onClick: invert,
          },
        ]
      : []),
    ...(hidden.length
      ? [{ key: "drop", label: t("skills.dropOutside"), onClick: drop }]
      : []),
    ...(enable && active
      ? [
          {
            key: "upload",
            label: t("skills.uploadToPool"),
            onClick: () => begin("upload"),
          },
        ]
      : []),
    ...(active
      ? [
          {
            key: "delete",
            danger: true,
            label: t("common.delete") + " (" + names.size + ")",
            onClick: () =>
              void run(() =>
                remove(() =>
                  requestAnimationFrame(
                    () => menuTrigger.current?.focus({ preventScroll: true }),
                  ),
                ),
              ),
          },
        ]
      : []),
  ];
  const verb = t(
    confirm === "upload"
      ? "skills.uploadToPool"
      : confirm === "enable"
      ? "common.enable"
      : "common.disable",
  );
  return (
    <div
      role="group"
      aria-label={t("skills.batchOperation")}
      className={css.bar}
    >
      <strong role="status">
        {active
          ? t("skills.selectedCount", { count: names.size })
          : t("skills.choose")}
      </strong>
      {enable && (
        <button
          className={css.selectAll}
          title={selectAll.label}
          aria-label={selectAll.label}
          disabled={busy || selectAll.disabled}
          onClick={selectAll.onClick}
        >
          <span>{selectAll.label}</span>
          <span>{t("skills.selectAll")}</span>
        </button>
      )}
      {!!hidden.length && (
        <button
          ref={inspectTrigger}
          disabled={busy}
          aria-haspopup={owner ? "dialog" : undefined}
          aria-expanded={owner ? !!inspect : undefined}
          onClick={() => setInspect(true)}
        >
          {title}
        </button>
      )}
      <div className={css.ops} ref={ops}>
        {active &&
          (enable ? (
            <>
              <button
                className={css.batchAction}
                disabled={busy || !changes(true).length}
                onClick={() => begin("enable")}
              >
                {t("common.enable")}
              </button>
              <button
                className={css.batchAction}
                disabled={busy || !changes(false).length}
                onClick={() => begin("disable")}
              >
                {t("common.disable")}
              </button>
            </>
          ) : (
            <button disabled={busy} onClick={transfer}>
              {t("skillPool.broadcast")}
            </button>
          ))}
        <Dropdown
          placement="topRight"
          open={menu}
          onOpenChange={setMenu}
          trigger={["click"]}
          autoFocus
          menu={{ items: actions }}
        >
          <button
            ref={menuTrigger}
            aria-label={t("common.actions")}
            disabled={busy}
          >
            <Ellipsis size={18} />
          </button>
        </Dropdown>
        <button
          aria-label={t("skills.clearSelection")}
          disabled={busy}
          onClick={close}
        >
          <X size={17} />
        </button>
      </div>
      {/* Mount open so an immediate Escape cannot race the initial open effect. */}
      {(!owner || inspect) && (
        <Modal
          cancelButtonProps={{ autoFocus: true }}
          open={inspect === true}
          title={title}
          // Restore only after the dialog and expanded marker leave the DOM.
          focusTriggerAfterClose={owner ? false : undefined}
          onCancel={() => setInspect(owner ? "closing" : false)}
          afterClose={() => {
            if (inspect !== "closing") return;
            handoff.current = "cancel";
            setInspect(false);
          }}
          onOk={() => {
            if (owner) handoff.current = "drop";
            setInspect(false);
            drop();
          }}
          okText={t("skills.dropOutside")}
        >
          <div className={css.names}>
            {hidden.map((n) => (
              <div key={n}>{n}</div>
            ))}
          </div>
        </Modal>
      )}
      <Modal
        cancelButtonProps={{ autoFocus: true }}
        afterClose={() => lastTrigger.current?.focus({ preventScroll: true })}
        open={valid}
        title={verb + " (" + targets.length + ")"}
        onCancel={() => setConfirm("")}
        okButtonProps={{ danger: confirm === "disable" }}
        okText={verb + " (" + targets.length + ")"}
        onOk={() => {
          if (!valid || snapshot.current !== reviewKey) return;
          snapshot.current = "";
          setConfirm("");
          if (confirm === "upload")
            void run(async () => {
              await transfer();
            });
          else
            void run(() => (confirm === "enable" ? enable : disable)!(targets));
        }}
      >
        {confirm === "upload" && <p>{t("skills.uploadToPoolHint")}</p>}
        <SelectionReview
          names={targets}
          hidden={outside}
          owner={owner}
          selected={names.size}
          verb={verb}
        />{" "}
      </Modal>
    </div>
  );
}

export function ItemMenu({
  name,
  origin,
  disabled,
  edit,
  upload,
  remove,
  pending = false,
  items = [],
}: {
  disabled: boolean;
  name: string;
  origin?: SkillSpec["installation_origin"];
  edit: () => void;
  upload?: () => void;
  remove?: () => void;
  pending?: boolean;
  items?: NonNullable<MenuProps["items"]>;
}) {
  const { t } = useTranslation();
  const menu = useRef<HTMLButtonElement>(null);
  const editLabel = useRef<HTMLSpanElement>(null);
  const [feedbackId, setFeedbackId] = useState<string>();
  const linked = hasCommunityFeedback(origin);
  const feedback: MenuProps["items"] = linked
    ? [
        {
          key: "feedback",
          label: t("communityFeedback.reportIssue"),
          icon: <MessageSquareText size={15} />,
          onClick: ({ domEvent }) => {
            // Enter must not activate the trigger again after focus moves.
            domEvent.preventDefault();
            menu.current?.focus({ preventScroll: true });
            setFeedbackId(origin.resource_id);
          },
        },
      ]
    : [];
  return (
    <>
      <Dropdown
        disabled={disabled}
        placement="bottomRight"
        trigger={["click"]}
        autoFocus
        onOpenChange={(open) => {
          // Dropdown defers autofocus even when Escape has already closed it.
          // Its exit transition retains the portal and freezes React props.
          const list = editLabel.current?.closest<HTMLElement>('[role="menu"]');
          list?.toggleAttribute("inert", !open);
        }}
        menu={{
          onClick: ({ domEvent }) => domEvent.stopPropagation(),
          items: [
            ...feedback,
            {
              disabled: pending,
              key: "edit",
              label: <span ref={editLabel}>{t("common.edit")}</span>,
              icon: <Pencil size={15} />,
              onClick: () => {
                menu.current?.focus({ preventScroll: true });
                edit();
              },
            },
            ...(upload
              ? [
                  {
                    key: "upload",
                    label: t("skills.uploadToPool"),
                    icon: <Upload size={15} />,
                    onClick: upload,
                  },
                ]
              : []),
            ...items,
            ...(remove
              ? [
                  { type: "divider" as const },
                  {
                    key: "delete",
                    danger: true,
                    disabled: pending,
                    label: t("common.delete"),
                    icon: <Trash2 size={15} />,
                    onClick: () => remove(),
                  },
                ]
              : []),
          ],
        }}
      >
        <button
          type="button"
          disabled={disabled}
          onClick={(e) => e.stopPropagation()}
          ref={menu}
          data-skill-trigger={name}
          className={css.itemMenu}
          aria-label={t("common.actions") + " · " + name}
        >
          <Ellipsis size={17} />
        </button>
      </Dropdown>
      {linked && feedbackId === origin.resource_id && (
        <span
          style={{ display: "contents" }}
          onClick={(event) => event.stopPropagation()}
          onKeyDown={(event) => event.stopPropagation()}
        >
          <PostComposer
            origin={origin}
            resourceName={name}
            onClose={() => {
              setFeedbackId(undefined);
              menu.current?.focus({ preventScroll: true });
            }}
          />
        </span>
      )}
    </>
  );
}
