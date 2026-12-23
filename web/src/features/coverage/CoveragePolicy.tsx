import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { apiGet, apiPost } from "../../api/http";
import { queryKeys } from "../../api/queryKeys";
import { errorMessage } from "../../lib/errorMessage";
import type { Mode, Rule, Rules } from "./domain";
import "./coverage.css";

type Policy = {
  mode: Mode;
  rules: Rules;
  revision: number;
  updated_at: string;
  updated_by: string;
};

function Editor({ initial }: { initial: Policy }) {
  const [values, set] = useState(initial.rules);
  const [saving, setSaving] = useState(false);
  const [message, notify] = useState("");
  const client = useQueryClient();
  function update(chip: string, patch: Partial<Rule>) {
    set({ ...values, [chip]: { ...values[chip], ...patch } });
    notify("");
  }
  async function save() {
    setSaving(true);
    try {
      const data = await apiPost<Policy>(
        "/api/coverage/policy?mode=" + initial.mode,
        { revision: initial.revision, rules: values },
      );
      client.setQueryData(["coverage-policy", initial.mode], data);
      void client.invalidateQueries({ queryKey: queryKeys.coverage.prefix() });
      notify("策略已保存");
    } catch (e) {
      notify(errorMessage(e));
    } finally {
      setSaving(false);
    }
  }
  return (
    <div className="cv-policy">
      <div className="cv-bar">
        <span>
          {initial.revision
            ? "已保存 · " + initial.updated_by + " · " + initial.updated_at
            : "系统默认策略"}
        </span>
        <button className="btn primary" disabled={saving} onClick={save}>
          {saving ? "正在保存…" : "保存策略"}
        </button>
      </div>
      {message && <p role="status">{message}</p>}
      <div className="cv-scroll">
        <table>
          <thead>
            <tr>
              <th>芯片</th>
              <th>项目</th>
              <th>纳入统计</th>
              <th>ECC OFF</th>
              <th>关注的 app_name（逗号分隔，留空为全部）</th>
            </tr>
          </thead>
          <tbody>
            {Object.entries(values).map(([chip, v]) => (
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
                      update(chip, { enabled: e.target.checked })
                    }
                  />
                </td>
                <td>
                  <input
                    aria-label={chip + " ECC OFF"}
                    type="checkbox"
                    disabled={!v.enabled || ["X301", "N300"].includes(chip)}
                    checked={v.ecc_off}
                    onChange={(e) =>
                      update(chip, { ecc_off: e.target.checked })
                    }
                  />
                </td>
                <td>
                  <input
                    aria-label={chip + " 应用名单"}
                    type="text"
                    disabled={!v.enabled}
                    defaultValue={v.apps.join(", ")}
                    placeholder="全部应用"
                    onChange={(e) =>
                      update(chip, {
                        apps: e.target.value.split(/[,，\s]+/).filter(Boolean),
                      })
                    }
                  />
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

export function CoveragePolicy() {
  const [mode, setMode] = useState<Mode>("master");
  const q = useQuery({
    queryKey: ["coverage-policy", mode],
    queryFn: () => apiGet<Policy>("/api/coverage/policy?mode=" + mode),
    refetchOnWindowFocus: false,
  });
  return (
    <section className="cv cv-panel">
      <div className="cv-bar">
        <h2>测试覆盖策略</h2>
        <select
          aria-label="策略模式"
          value={mode}
          onChange={(e) => setMode(e.target.value as Mode)}
        >
          <option value="master">Master 日常构建</option>
          <option value="release">Release 构建</option>
        </select>
      </div>
      <p>
        仅统计已启用芯片中符合应用配置的用例，含独立调度的 8 卡任务。X301 和
        N300 仅统计 ECC ON。两种模式独立保存。
      </p>
      {q.error ? (
        <p role="alert">{errorMessage(q.error)}</p>
      ) : q.data ? (
        <Editor key={mode + q.data.revision} initial={q.data} />
      ) : (
        <p>加载中…</p>
      )}
    </section>
  );
}
