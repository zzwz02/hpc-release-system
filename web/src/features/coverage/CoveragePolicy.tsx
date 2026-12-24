import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Plus, Trash2 } from "lucide-react";
import { apiGet, apiPost } from "../../api/http";
import { queryKeys } from "../../api/queryKeys";
import { confirmDialog } from "../../lib/confirm";
import { errorMessage } from "../../lib/errorMessage";
import type { Mode, Rule, Rules } from "./domain";
import "./coverage.css";

type Policy = {
  mode: Mode;
  rules: Rules;
  presets: Rules;
  revision: number;
  updated_at: string;
  updated_by: string;
};
const modes = { master: "Master 日常构建", release: "Release 构建" };

function NewChip({
  rules,
  presets,
  onAdd,
  onCancel,
}: {
  rules: Rules;
  presets: Rules;
  onAdd: (chip: string, rule: Rule) => void;
  onCancel: () => void;
}) {
  const [name, setName] = useState("");
  const [project, setProject] = useState("maca");
  const [enabled, setEnabled] = useState(false);
  const chip = name.trim().toUpperCase();
  const preset = presets[chip];
  const projects = [
    ...new Set(Object.values(presets).map((rule) => rule.project)),
  ];
  const error = !name
    ? ""
    : !/^[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$/.test(name.trim())
      ? "型号需以英文字母或数字开头，最多 64 位，可包含点、下划线和短横线。"
      : rules[chip]
        ? chip + " 已在列表中，请直接修改该行。"
        : "";
  return (
    <form
      className="cv-new-chip"
      aria-label="新增芯片"
      onSubmit={(event) => {
        event.preventDefault();
        if (!chip || error) return;
        onAdd(chip, {
          ...(preset ?? { project, ecc_off: false, apps: [] }),
          enabled,
        });
      }}
    >
      <div className="cv-bar">
        <label>
          芯片型号
          <input
            autoFocus
            value={name}
            onChange={(e) => setName(e.target.value)}
            list="cv-chip-presets"
            placeholder="例如 X401"
            aria-invalid={!!error}
          />
        </label>
        <datalist id="cv-chip-presets">
          {Object.keys(presets)
            .filter((key) => !rules[key])
            .map((key) => (
              <option value={key} key={key} />
            ))}
        </datalist>
        <label>
          所属项目
          <select
            value={preset?.project ?? project}
            disabled={!!preset}
            onChange={(e) => setProject(e.target.value)}
          >
            {projects.map((p) => (
              <option key={p}>{p}</option>
            ))}
          </select>
        </label>
        <label>
          <input
            type="checkbox"
            checked={enabled}
            onChange={(e) => setEnabled(e.target.checked)}
          />
          纳入统计
        </label>
        <button className="btn primary sm cv-push" disabled={!chip || !!error}>
          添加到列表
        </button>
        <button className="btn sm" type="button" onClick={onCancel}>
          取消
        </button>
      </div>
      {error ? (
        <div role="alert" className="cv-bad">
          {error}
        </div>
      ) : (
        <div className="cv-time">
          {preset
            ? "将使用该型号的默认项目、ECC 和应用名单。"
            : "型号请与 app_info.json 中的 supported_chip 保持一致。"}
          添加后可在列表调整规则，保存策略后生效。
        </div>
      )}
    </form>
  );
}

export function CoveragePolicy() {
  const [mode, setMode] = useState<Mode>("master");
  const [draft, setDraft] = useState<Pick<Policy, "revision" | "rules"> | null>(
    null,
  );
  const [adding, setAdding] = useState(false);
  const [enabledOnly, setEnabledOnly] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const client = useQueryClient();
  const q = useQuery({
    queryKey: ["coverage-policy", mode],
    queryFn: () => apiGet<Policy>("/api/coverage/policy?mode=" + mode),
    refetchOnWindowFocus: false,
  });
  const policy = q.data;
  const rules = draft?.rules ?? policy?.rules ?? {};
  const entries = Object.entries(rules);
  const active = entries.filter(([, v]) => v.enabled);
  const visible = enabledOnly ? active : entries;

  function change(next: Rules) {
    if (!policy) return;
    setDraft({ revision: draft?.revision ?? policy.revision, rules: next });
    setError("");
  }
  async function remove(chip: string) {
    if (
      !(await confirmDialog({
        title: "删除芯片 " + chip + "？",
        body:
          "保存策略后，" +
          modes[mode] +
          " 将不再显示或统计该型号。另一种构建模式和已保存的历史快照不变。",
        confirmText: "确认删除",
        danger: true,
      }))
    )
      return;
    const next = { ...rules };
    delete next[chip];
    change(next);
  }
  async function switchMode(next: Mode) {
    if (
      (draft || adding) &&
      !(await confirmDialog({
        title: "放弃未保存的更改？",
        body: "切换构建模式将丢弃当前编辑的内容。",
        confirmText: "放弃并切换",
        danger: true,
      }))
    )
      return;
    setDraft(null);
    setAdding(false);
    setError("");
    setMode(next);
  }
  async function save() {
    if (!draft) return;
    setSaving(true);
    try {
      const data = await apiPost<Policy>(
        "/api/coverage/policy?mode=" + mode,
        draft,
      );
      client.setQueryData(["coverage-policy", mode], data);
      void client.invalidateQueries({ queryKey: queryKeys.coverage.prefix() });
      setDraft(null);
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setSaving(false);
    }
  }

  return (
    <section className="cv cv-panel">
      <div className="cv-bar">
        <h2>测试覆盖策略</h2>
        <select
          aria-label="策略模式"
          value={mode}
          disabled={saving}
          onChange={(e) => void switchMode(e.target.value as Mode)}
        >
          <option value="master">{modes.master}</option>
          <option value="release">{modes.release}</option>
        </select>
      </div>
      <p className="cv-time">
        两种模式独立保存。仅统计已启用芯片中符合应用配置的用例，含独立调度的 8
        卡任务。X301 和 N300 仅统计 ECC ON。
      </p>
      {q.error ? (
        <p role="alert">{errorMessage(q.error)}</p>
      ) : policy ? (
        <fieldset className="cv-policy" disabled={saving}>
          <div className="cv-bar cv-policy-actions">
            <label>
              <input
                type="checkbox"
                checked={enabledOnly}
                onChange={(e) => setEnabledOnly(e.target.checked)}
              />
              仅看已启用（{active.length} / {entries.length}）
            </label>
            <span className="cv-push" role="status">
              {draft
                ? "有未保存的更改"
                : policy.revision
                  ? "已保存 · " + policy.updated_by + " · " + policy.updated_at
                  : "系统默认策略"}
            </span>
            <button
              type="button"
              className="btn sm"
              disabled={adding}
              onClick={() => setAdding(true)}
            >
              <Plus size={15} aria-hidden="true" />
              新增芯片
            </button>
            <button
              type="button"
              className="btn primary sm"
              disabled={!draft || adding}
              onClick={save}
            >
              {saving ? "正在保存…" : "保存策略"}
            </button>
          </div>
          {adding && (
            <NewChip
              rules={rules}
              presets={policy.presets}
              onCancel={() => setAdding(false)}
              onAdd={(chip, rule) => {
                change({ [chip]: rule, ...rules });
                if (!rule.enabled) setEnabledOnly(false);
                setAdding(false);
              }}
            />
          )}
          {error && (
            <p role="alert" className="cv-bad">
              {error}
            </p>
          )}
          <div className="cv-scroll">
            <table>
              <thead>
                <tr>
                  <th>芯片</th>
                  <th>项目</th>
                  <th>纳入统计</th>
                  <th>ECC OFF</th>
                  <th>关注的 app_name（逗号分隔，留空为全部）</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody key={policy.revision}>
                {visible.map(([chip, v]) => {
                  const update = (patch: Partial<Rule>) =>
                    change({ ...rules, [chip]: { ...v, ...patch } });
                  return (
                    <tr key={chip}>
                      <td>
                        <strong>{chip}</strong>
                      </td>
                      <td>{v.project}</td>
                      <td>
                        <input
                          aria-label={chip + " 纳入统计"}
                          type="checkbox"
                          checked={v.enabled}
                          onChange={(e) =>
                            update({ enabled: e.target.checked })
                          }
                        />
                      </td>
                      <td>
                        <input
                          aria-label={chip + " ECC OFF"}
                          type="checkbox"
                          disabled={
                            !v.enabled ||
                            policy.presets[chip]?.ecc_off === false
                          }
                          checked={v.ecc_off}
                          onChange={(e) =>
                            update({ ecc_off: e.target.checked })
                          }
                        />
                      </td>
                      <td>
                        <input
                          aria-label={chip + " 应用名单"}
                          type="text"
                          defaultValue={v.apps.join(", ")}
                          placeholder="全部应用"
                          onChange={(e) =>
                            update({
                              apps: e.target.value
                                .split(/[,，\s]+/)
                                .filter(Boolean),
                            })
                          }
                        />
                      </td>
                      <td>
                        <button
                          className="btn sm cv-delete"
                          type="button"
                          aria-label={"删除芯片 " + chip}
                          onClick={() => void remove(chip)}
                        >
                          <Trash2 size={14} aria-hidden="true" />
                          删除
                        </button>
                      </td>
                    </tr>
                  );
                })}
                {!visible.length && (
                  <tr>
                    <td className="cv-empty" colSpan={6}>
                      {enabledOnly
                        ? "暂无已启用芯片，取消筛选可查看全部。"
                        : "暂无芯片，请点击“新增芯片”添加。"}
                    </td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>
        </fieldset>
      ) : (
        <p>正在读取策略…</p>
      )}
    </section>
  );
}
