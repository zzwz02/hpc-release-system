import { useCallback, useEffect, useState, type FormEvent } from "react";
import { CalendarClock } from "lucide-react";
import { apiGet, apiPost } from "../../api/http";
import { formatServerTime } from "../../lib/time";
import { toast } from "../../lib/toast";
import type { AutoWeeklySchedule } from "../weeklyReport/autoWeeklyReportApi";

const API_BASE = "/api/weekly-report/auto/schedule";

const WEEKDAY_OPTIONS = [
  { value: 0, label: "周一" },
  { value: 1, label: "周二" },
  { value: 2, label: "周三" },
  { value: 3, label: "周四" },
  { value: 4, label: "周五" },
  { value: 5, label: "周六" },
  { value: 6, label: "周日" },
];

const STATUS_LABEL: Record<string, string> = {
  running: "运行中",
  completed: "已完成",
  failed: "失败",
  cancelled: "已中止",
  skipped: "已跳过",
};

function formatTimeValue(hour: number, minute: number): string {
  return `${String(hour).padStart(2, "0")}:${String(minute).padStart(2, "0")}`;
}

export function WeeklyReportScheduleSettings() {
  const [saved, setSaved] = useState<AutoWeeklySchedule>();
  const [enabled, setEnabled] = useState(true);
  const [jiraGroup, setJiraGroup] = useState("pde_hpc");
  const [weekday, setWeekday] = useState(6);
  const [timeText, setTimeText] = useState("03:00");
  const [busy, setBusy] = useState<"" | "load" | "save">("");
  const [error, setError] = useState("");

  const applyLoaded = useCallback((data: AutoWeeklySchedule) => {
    setSaved(data);
    setEnabled(data.enabled);
    setJiraGroup(data.jira_group);
    setWeekday(data.weekday);
    setTimeText(formatTimeValue(data.hour, data.minute));
  }, []);

  const load = useCallback(async () => {
    setBusy("load");
    setError("");
    try {
      const data = await apiGet<AutoWeeklySchedule>(API_BASE);
      applyLoaded(data);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : String(cause));
    } finally {
      setBusy("");
    }
  }, [applyLoaded]);

  useEffect(() => {
    let active = true;
    setBusy("load");
    setError("");
    apiGet<AutoWeeklySchedule>(API_BASE)
      .then((data) => {
        if (active) applyLoaded(data);
      })
      .catch((cause) => {
        if (active) setError(cause instanceof Error ? cause.message : String(cause));
      })
      .finally(() => {
        if (active) setBusy("");
      });
    return () => {
      active = false;
    };
  }, [applyLoaded]);

  const trimmedGroup = jiraGroup.trim();
  const timeMatch = /^(\d{2}):(\d{2})$/.exec(timeText.trim());
  const canSubmit = !busy && !!trimmedGroup && !!timeMatch;

  async function handleSave(event: FormEvent) {
    event.preventDefault();
    if (!canSubmit || !timeMatch) return;
    setBusy("save");
    setError("");
    try {
      const updated = await apiPost<AutoWeeklySchedule>(`${API_BASE}/save`, {
        enabled,
        jira_group: trimmedGroup,
        weekday,
        hour: Number(timeMatch[1]),
        minute: Number(timeMatch[2]),
      });
      applyLoaded(updated);
      toast.success("自动周报定时配置已保存");
    } catch (cause) {
      const message = cause instanceof Error ? cause.message : String(cause);
      setError(message);
      toast.error(message);
    } finally {
      setBusy("");
    }
  }

  const badge = saved?.enabled
    ? { className: "platform-badge success", label: "已启用" }
    : { className: "platform-badge neutral", label: "已停用" };

  const subtitle = !saved
    ? "正在加载配置…"
    : saved.enabled
      ? `每周${saved.weekday_label} ${formatTimeValue(saved.hour, saved.minute)}（北京时间）自动执行`
      : "已关闭定时自动生成，仅保留手动触发";

  return (
    <>
      <div className="platform-section-heading">
        <h2>自动周报定时任务</h2>
        <p>
          配置每周自动生成周报的触发时间与 JIRA 组。默认每周日凌晨 03:00 执行，统计上周日 00:00 至本周日 03:00，周报日期自动设为当周周五。
        </p>
      </div>
      {error && (
        <div role="alert" className="platform-error">
          {error}
        </div>
      )}
      <form
        className="platform-card"
        data-testid="weekly-report-schedule-pane"
        aria-label="自动周报定时配置"
        onSubmit={(event) => void handleSave(event)}
      >
        <header className="platform-card-header">
          <div>
            <h3>定时执行策略</h3>
            <p>{subtitle}</p>
          </div>
          <div className="platform-footer-actions">
            {saved && <span className={badge.className}>{badge.label}</span>}
            <button
              type="button"
              className="btn"
              disabled={!!busy}
              onClick={() => void load()}
            >
              刷新
            </button>
          </div>
        </header>

        <div className="platform-card-body">
          <div className="platform-toggle-bar">
            <label className="platform-checkbox">
              <input
                type="checkbox"
                disabled={!!busy}
                checked={enabled}
                onChange={(event) => setEnabled(event.target.checked)}
              />
              启用每周定时自动生成周报
            </label>
            <span className="platform-help">按下方排程自动拉取 JIRA 更新并生成周报</span>
          </div>

          <fieldset className="platform-form-fields platform-form-cols-3" disabled={!!busy}>
            <div className="repro-form-field">
              <label htmlFor="weekly-schedule-group">JIRA 组</label>
              <input
                id="weekly-schedule-group"
                className="input"
                required
                value={jiraGroup}
                onChange={(event) => setJiraGroup(event.target.value)}
                placeholder="pde_hpc"
              />
              <small className="platform-help">默认统计并作为自动周报页面的默认 JIRA 组。</small>
            </div>

            <div className="repro-form-field">
              <label htmlFor="weekly-schedule-weekday">每周执行日</label>
              <select
                id="weekly-schedule-weekday"
                className="input"
                value={weekday}
                onChange={(event) => setWeekday(Number(event.target.value))}
              >
                {WEEKDAY_OPTIONS.map((option) => (
                  <option key={option.value} value={option.value}>
                    {option.label}
                  </option>
                ))}
              </select>
              <small className="platform-help">默认周日，覆盖整周研发与发布更新。</small>
            </div>

            <div className="repro-form-field">
              <label htmlFor="weekly-schedule-time">执行时间（北京时间）</label>
              <input
                id="weekly-schedule-time"
                className="input"
                type="time"
                required
                value={timeText}
                onChange={(event) => setTimeText(event.target.value)}
              />
              <small className="platform-help">24 小时制北京时间，默认 03:00。</small>
            </div>
          </fieldset>

          <div className="platform-schedule platform-schedule-box">
            <CalendarClock size={18} />
            <div className="platform-schedule-lines">
              <strong>统计窗口与执行计划</strong>
              <p>
                固定统计规则：无论定时还是手动生成，均按当周周报日期（周五）自动统计上周日 00:00 至本周日 03:00（不含，未到则截止到当前时间），周报日期设为当周周五。
              </p>
              {saved?.enabled && saved.next_run_at && (
                <p role="status">
                  下次预计执行：{saved.next_run_at} · 周报日期 {saved.next_report_date} · 统计窗口{" "}
                  {saved.next_window_since} ～ {saved.next_window_until}
                </p>
              )}
              {saved?.last_triggered_at && (
                <p>
                  最近一次触发：{formatServerTime(saved.last_triggered_at)} · 周报{" "}
                  {saved.last_scheduled_report_date} · 状态{" "}
                  {STATUS_LABEL[saved.last_status] ?? saved.last_status}
                  {saved.last_error ? ` · ${saved.last_error}` : ""}
                </p>
              )}
            </div>
          </div>
        </div>

        <footer className="platform-card-footer">
          <span className="platform-help">
            {saved?.updated_at
              ? `最近保存：${saved.updated_by} · ${formatServerTime(saved.updated_at)}`
              : "保存后立即生效，无需重启网站。"}
          </span>
          <div className="platform-footer-actions">
            <button type="submit" className="btn primary" disabled={!canSubmit}>
              {busy === "save" ? "正在保存…" : "保存"}
            </button>
          </div>
        </footer>
      </form>
    </>
  );
}
