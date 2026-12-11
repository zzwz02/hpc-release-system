import { EmptyState } from "../../components/EmptyState";
import type {
  FailureFilterOptionsResponse,
  FailureRecordFilters,
  FailureSummaryGroup,
} from "./cicdAgentApi";
import {
  SUMMARY_COLLAPSED_LIMIT,
  SUMMARY_GROUP_OPTIONS,
  responsibilityStatusLabel,
  summaryDisplayValue,
  summaryGroupLabel,
  userDisplayLabel,
  type SummaryGroupKey,
} from "./failureFormatters";

interface FailureFilterBarProps {
  filters: FailureRecordFilters;
  filterOptions?: FailureFilterOptionsResponse;
  codeOwnerOptions: string[];
  displayNames: Record<string, string>;
  summaryGroup: SummaryGroupKey;
  summaryGroups: FailureSummaryGroup[];
  allSummaryGroupsCount: number;
  summaryExpanded: boolean;
  currentSummaryFilterValue: string;
  onUpdateFilter: (key: keyof FailureRecordFilters, value: string | boolean) => void;
  onApplySummaryFilter: (groupValue: string) => void;
  onClearSummaryFilter: () => void;
  onChangeSummaryGroup: (value: SummaryGroupKey) => void;
  onToggleSummaryExpanded: () => void;
}

export function FailureFilterBar({
  filters,
  filterOptions,
  codeOwnerOptions,
  displayNames,
  summaryGroup,
  summaryGroups,
  allSummaryGroupsCount,
  summaryExpanded,
  currentSummaryFilterValue,
  onUpdateFilter,
  onApplySummaryFilter,
  onClearSummaryFilter,
  onChangeSummaryGroup,
  onToggleSummaryExpanded,
}: FailureFilterBarProps) {
  return (
    <>
      <section className="panel cicd-agent-filter-panel">
        <div className="cicd-agent-filters">
          <FilterInput
            label="开始时间"
            type="date"
            value={filters.date_from}
            onChange={(v) => onUpdateFilter("date_from", v)}
          />
          <FilterInput
            label="结束时间"
            type="date"
            value={filters.date_to}
            onChange={(v) => onUpdateFilter("date_to", v)}
          />
          <FilterSelect
            label="Code Owner"
            value={filters.code_owner}
            options={codeOwnerOptions}
            formatOption={(v) => userDisplayLabel(v, displayNames)}
            onChange={(v) => onUpdateFilter("code_owner", v)}
          />
          <FilterSelect
            label="责任人"
            value={filters.owner_account}
            options={filterOptions?.owner_accounts ?? []}
            formatOption={(v) => userDisplayLabel(v, displayNames)}
            onChange={(v) => onUpdateFilter("owner_account", v)}
          />
          <FilterSelect
            label="镜像版本"
            value={filters.maca_version}
            options={filterOptions?.maca_versions ?? []}
            onChange={(v) => onUpdateFilter("maca_version", v)}
          />
          <FilterSelect
            label="Project"
            value={filters.maca_project}
            options={filterOptions?.maca_projects ?? []}
            onChange={(v) => onUpdateFilter("maca_project", v)}
          />
          <FilterSelect
            label="Chip"
            value={filters.chip}
            options={filterOptions?.chips ?? []}
            onChange={(v) => onUpdateFilter("chip", v)}
          />
          <FilterSelect
            label="Stage"
            value={filters.normalized_stage}
            options={filterOptions?.stages ?? []}
            onChange={(v) => onUpdateFilter("normalized_stage", v)}
          />
          <FilterSelect
            label="Job_Type"
            value={filters.job_type}
            options={filterOptions?.job_types ?? []}
            onChange={(v) => onUpdateFilter("job_type", v)}
          />
          <FilterSelect
            label="认定状态"
            value={filters.responsibility_status}
            options={filterOptions?.responsibility_statuses ?? []}
            formatOption={responsibilityStatusLabel}
            onChange={(v) => onUpdateFilter("responsibility_status", v)}
          />
        </div>
      </section>

      <section className="cicd-agent-summary-section">
        <div className="cicd-agent-summary-head">
          <div>
            <h3>聚合</h3>
            <span className="muted small">
              显示 {summaryGroups.length} / {allSummaryGroupsCount} 个分组
            </span>
          </div>
          <div className="cicd-agent-summary-actions">
            {currentSummaryFilterValue && (
              <button className="btn sm" type="button" onClick={onClearSummaryFilter}>
                返回上层
              </button>
            )}
            <select
              value={summaryGroup}
              onChange={(event) => onChangeSummaryGroup(event.target.value as SummaryGroupKey)}
              aria-label="聚合维度"
            >
              {SUMMARY_GROUP_OPTIONS.map((option) => (
                <option key={option.value} value={option.value}>{option.label}</option>
              ))}
            </select>
          </div>
        </div>
        {currentSummaryFilterValue && (
          <div className="cicd-agent-summary-crumb">
            当前聚合筛选：{summaryGroupLabel(summaryGroup)} ={" "}
            <b>{summaryDisplayValue(summaryGroup, currentSummaryFilterValue, displayNames)}</b>
          </div>
        )}
        <div className="cicd-agent-summary-grid">
          {summaryGroups.length ? summaryGroups.map((group) => (
            <button
              type="button"
              key={group.group}
              className="panel cicd-agent-summary-card"
              onClick={() => onApplySummaryFilter(group.group)}
            >
              <span>{summaryDisplayValue(summaryGroup, group.group, displayNames)}</span>
              <strong className="num">{group.failure_count}</strong>
              <small className="num">{group.job_count} jobs · {group.project_count} projects</small>
            </button>
          )) : (
            <EmptyState compact className="panel grid-span-all" title="暂无聚合数据" />
          )}
        </div>
        {allSummaryGroupsCount > SUMMARY_COLLAPSED_LIMIT && (
          <div className="cicd-agent-summary-more">
            <button className="btn sm" type="button" onClick={onToggleSummaryExpanded}>
              {summaryExpanded ? "收起" : `显示全部 ${allSummaryGroupsCount} 个分组`}
            </button>
          </div>
        )}
      </section>
    </>
  );
}

function FilterInput({
  label,
  type,
  value,
  onChange,
}: {
  label: string;
  type: string;
  value?: string;
  onChange: (value: string) => void;
}) {
  return (
    <label>
      {label}
      <input type={type} value={value ?? ""} onChange={(event) => onChange(event.target.value)} />
    </label>
  );
}

function FilterSelect({
  label,
  value,
  options,
  formatOption,
  onChange,
}: {
  label: string;
  value?: string;
  options: string[];
  formatOption?: (value: string) => string;
  onChange: (value: string) => void;
}) {
  return (
    <label>
      {label}
      <select value={value ?? ""} onChange={(event) => onChange(event.target.value)}>
        <option value="">全部</option>
        {options.filter(Boolean).map((option) => (
          <option key={option} value={option}>{formatOption ? formatOption(option) : option}</option>
        ))}
      </select>
    </label>
  );
}
