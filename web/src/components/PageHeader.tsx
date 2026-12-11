import type { ReactNode } from "react";

export interface PageHeaderProps {
  title: ReactNode;
  subtitle?: ReactNode;
  meta?: ReactNode;
  actions?: ReactNode;
  className?: string;
  headingLevel?: 1 | 2;
  "data-testid"?: string;
}

export function PageHeader({
  title,
  subtitle,
  meta,
  actions,
  className,
  headingLevel = 2,
  "data-testid": testId,
}: PageHeaderProps) {
  const classes = ["page-toolbar", className].filter(Boolean).join(" ");
  const Heading = headingLevel === 1 ? "h1" : "h2";

  return (
    <div className={classes} data-testid={testId}>
      {subtitle ? (
        <div className="page-toolbar-title-group">
          <Heading>{title}</Heading>
          <p className="page-toolbar-subtitle">{subtitle}</p>
        </div>
      ) : (
        <Heading>{title}</Heading>
      )}
      {meta && <div className="page-toolbar-meta">{meta}</div>}
      {actions && <div className="page-toolbar-actions">{actions}</div>}
    </div>
  );
}
