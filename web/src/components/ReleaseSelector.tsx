export interface ReleaseOption {
  id: string;
  name: string;
  phase?: string;
}

export interface ReleaseSelectorProps {
  releases: ReleaseOption[];
  value: string;
  onChange: (releaseId: string) => void;
  ariaLabel: string;
  label?: string;
  disabled?: boolean;
  className?: string;
  renderOptionLabel?: (release: ReleaseOption) => string;
  emptyText?: string;
  "data-testid"?: string;
}

export function ReleaseSelector({
  releases,
  value,
  onChange,
  ariaLabel,
  label,
  disabled = false,
  className,
  renderOptionLabel,
  emptyText = "暂无版本",
  "data-testid": testId,
}: ReleaseSelectorProps) {
  if (!releases.length) {
    return (
      <span className={["muted small", className].filter(Boolean).join(" ")} data-testid={testId}>
        {emptyText}
      </span>
    );
  }

  const select = (
    <select
      className={["input select-inline", className].filter(Boolean).join(" ")}
      value={value}
      onChange={(event) => onChange(event.target.value)}
      aria-label={ariaLabel}
      disabled={disabled}
      data-testid={testId}
    >
      {releases.map((release) => (
        <option key={release.id} value={release.id}>
          {renderOptionLabel ? renderOptionLabel(release) : release.name}
        </option>
      ))}
    </select>
  );

  if (!label) return select;

  return (
    <label className="release-selector-field">
      <span className="field-label">{label}</span>
      {select}
    </label>
  );
}
