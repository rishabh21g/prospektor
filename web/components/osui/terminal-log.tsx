/* From Open Source UI (opensourceui.in, MIT, © Bidyut Kundu). Re-skinned to Prospektor's tokens:
   flat on the sheet, no window dots and no blinking cursor; the header takes an action slot,
   and long lines scroll sideways instead of wrapping mid-command. */

import { forwardRef, type ComponentPropsWithoutRef, type ReactNode } from "react";

import { cn } from "../../lib/utils";

export type TerminalLogLine = {
  type: "cmd" | "out" | "ok" | "err";
  text: string;
};

export type TerminalLogCardProps = Readonly<
  {
    title?: string;
    prompt?: string;
    lines: TerminalLogLine[];
    status?: ReactNode;
    /** Header control, placed at the right edge. */
    action?: ReactNode;
  } & ComponentPropsWithoutRef<"div">
>;

const lineColors: Record<TerminalLogLine["type"], string> = {
  cmd: "text-ink",
  out: "text-ink",
  ok: "text-verified",
  err: "text-danger",
};

export const TerminalLogCard = forwardRef<HTMLDivElement, TerminalLogCardProps>(
  ({ className, title = "zsh", prompt = "$", lines, status, action, ...props }, ref) => (
    <div
      ref={ref}
      data-slot="terminal-log-card"
      className={cn(
        "w-full min-w-0 overflow-hidden rounded-control border border-line-strong bg-paper-sunk font-mono text-[13px]",
        className,
      )}
      {...props}
    >
      <div
        data-slot="terminal-log-card-header"
        className="flex min-h-11 items-center gap-3 border-b border-line py-1 pl-4 pr-1.5"
      >
        <span className="min-w-0 flex-1 truncate font-sans text-xs font-semibold text-ink-2">{title}</span>
        {action}
      </div>

      <div
        data-slot="terminal-log-card-body"
        tabIndex={0}
        role="group"
        aria-label={`${title} example`}
        className="overflow-x-auto px-4 py-4 leading-6"
      >
        {lines.map((line) => (
          <p
            key={`${line.type}-${line.text}`}
            data-slot="terminal-log-card-line"
            className={cn("whitespace-pre", lineColors[line.type])}
          >
            {line.type === "cmd" && (
              <span aria-hidden className="select-none text-ink-3">
                {prompt}{" "}
              </span>
            )}
            {line.text}
          </p>
        ))}
      </div>

      {status ? (
        <div
          data-slot="terminal-log-card-footer"
          className="border-t border-line px-4 py-2 font-sans text-xs leading-relaxed text-ink-2"
        >
          {status}
        </div>
      ) : null}
    </div>
  ),
);

TerminalLogCard.displayName = "TerminalLogCard";
