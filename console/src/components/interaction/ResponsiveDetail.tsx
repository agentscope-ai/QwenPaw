import { Fragment, useRef, useState, type ReactNode } from "react";
import { Popover, type PopoverProps } from "@agentscope-ai/design";
import BottomSheet from "./BottomSheet";

type Props = {
  compact: boolean;
  title: string;
  trigger: ReactNode;
  triggerTitle?: string;
  triggerClassName?: string;
  placement?: PopoverProps["placement"];
  bodyClassName?: string;
  children: ReactNode;
};

/** Mount the read-only body on demand. The caller owns data and retry. */
export function ResponsiveDetail({
  compact,
  title,
  trigger,
  triggerTitle,
  triggerClassName,
  placement,
  bodyClassName,
  children,
}: Props) {
  const [open, setOpen] = useState(false);
  // A closed popover may cache its last body, including asynchronous results.
  const [session, setSession] = useState(0);
  const change = (visible: boolean) => {
    if (visible && !open) setSession((n) => n + 1);
    setOpen(visible);
  };
  const button = useRef<HTMLButtonElement>(null);
  const body = useRef<HTMLDivElement>(null);
  const restore = () => button.current?.focus({ preventScroll: true });
  const opener = (
    <button
      ref={button}
      type="button"
      aria-haspopup={compact ? "dialog" : undefined}
      aria-expanded={open}
      title={triggerTitle}
      className={triggerClassName}
      onClick={compact ? () => change(true) : undefined}
      onKeyDown={(e) => {
        if (e.key === "Escape") setOpen(false);
        if (open && e.key === "Tab" && !e.shiftKey) {
          const first = body.current?.querySelector<HTMLElement>(
            'button:enabled,summary,a[href],[tabindex="0"]',
          );
          if (first) {
            e.preventDefault();
            first.focus();
          }
        }
      }}
    >
      {trigger}
    </button>
  );
  const content = (
    <div
      ref={body}
      className={bodyClassName}
      onKeyDown={(e) => {
        if (e.key === "Escape" && !e.defaultPrevented) {
          setOpen(false);
          restore();
        }
      }}
    >
      {!compact && <strong>{title}</strong>}
      {open && <Fragment key={session}>{children}</Fragment>}
    </div>
  );
  if (compact)
    return (
      <>
        {opener}
        <BottomSheet
          open={open}
          title={title}
          onOpenChange={change}
          onCloseFocus={restore}
        >
          {content}
        </BottomSheet>
      </>
    );
  return (
    <Popover
      trigger="click"
      placement={placement}
      open={open}
      onOpenChange={change}
      content={content}
    >
      {opener}
    </Popover>
  );
}
