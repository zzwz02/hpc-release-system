import type { ReactNode } from "react";
import { AlertCircle, AlertTriangle, CheckCircle2, Info } from "lucide-react";

export type NoticeTone = "error" | "warn" | "ok" | "info";

export interface NoticeProps {
  tone?: NoticeTone;
  role?: "alert" | "status";
  title?: ReactNode;
  actions?: ReactNode;
  className?: string;
  id?: string;
  "data-testid"?: string;
  children: ReactNode;
}

const TONE_ICON = {
  error: AlertCircle,
  warn: AlertTriangle,
  ok: CheckCircle2,
  info: Info,
} as const;

export function Notice({
  tone = "info",
  role,
  title,
  actions,
  className,
  id,
  "data-testid": testId,
  children,
}: NoticeProps) {
  const resolvedRole = role ?? (tone === "error" || tone === "warn" ? "alert" : "status");
  const Icon = TONE_ICON[tone];
  const classes = ["notice", `notice-${tone}`, className].filter(Boolean).join(" ");

  return (
    <div id={id} className={classes} role={resolvedRole} data-testid={testId}>
      <div className="notice-content">
        <span className="notice-icon" aria-hidden="true">
          <Icon size={16} />
        </span>
        <div className="notice-body">
          {title && <div className="notice-title">{title}</div>}
          <div className="notice-message">{children}</div>
        </div>
      </div>
      {actions && <div className="notice-actions">{actions}</div>}
    </div>
  );
}
