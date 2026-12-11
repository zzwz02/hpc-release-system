import type { MarkdownOutlineItem } from "../lib/markdown";

export interface MarkdownOutlineProps {
  items: MarkdownOutlineItem[];
  activeId?: string;
  title?: string;
  emptyText?: string;
  onSelect?: (id: string) => void;
  className?: string;
  "data-testid"?: string;
}

export function MarkdownOutline({
  items,
  activeId,
  title = "目录",
  emptyText = "这份文档暂无小标题。",
  onSelect,
  className,
  "data-testid": testId,
}: MarkdownOutlineProps) {
  const classes = ["md-outline", className].filter(Boolean).join(" ");

  return (
    <nav className={classes} aria-label={title} data-testid={testId}>
      <div className="md-outline-head">{title}</div>
      <div className="md-outline-list">
        {items.length === 0 ? (
          <div className="small muted p-6-8">{emptyText}</div>
        ) : (
          <ul className="md-outline-tree">
            {items.map((item, idx) => {
              const level = Math.min(Math.max(item.level, 1), 4);
              const isActive = activeId === item.id;
              return (
                <li
                  key={`${item.id}-${idx}`}
                  className={[
                    "md-outline-row",
                    `lv${level}`,
                    isActive && "active",
                  ]
                    .filter(Boolean)
                    .join(" ")}
                >
                  <a
                    href={`#${item.id}`}
                    title={item.title}
                    aria-current={isActive ? "location" : undefined}
                    onClick={onSelect ? () => onSelect(item.id) : undefined}
                  >
                    {item.title}
                  </a>
                </li>
              );
            })}
          </ul>
        )}
      </div>
    </nav>
  );
}
