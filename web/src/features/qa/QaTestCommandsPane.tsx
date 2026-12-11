import { useEffect, useRef, useState } from "react";
import { apiGet } from "../../api/http";
import { useAuth } from "../../api/AuthContext";
import { EmptyState } from "../../components/EmptyState";
import { FlatCommandTable, type CommandRow } from "../../components/FlatCommandTable";
import { Notice } from "../../components/Notice";
import { QaChipLegend } from "./QaChipLegend";
import { qaTestCommandsTableMetadata } from "../../lib/domainMetadata";
import { errorMessage } from "../../lib/errorMessage";

interface TestCommandsResponse {
  hpc_version: string;
  hpc_versions: string[];
  columns: string[];
  rows: CommandRow[];
  errors: { image: string; error: string }[];
}

function groupCommandGpus(rows: CommandRow[]): CommandRow[] {
  const groups = new Map<string, { row: CommandRow; gpus: Set<string> }>();
  for (const row of rows) {
    // Include hidden build labels so distinct Python/PyTorch builds stay separate.
    const key = JSON.stringify(Object.keys(row).filter(column => !qaTestCommandsTableMetadata.gpu_fields.includes(column)).sort().map(column => [column, row[column]]));
    let group = groups.get(key);
    if (!group) {
      group = { row, gpus: new Set() };
      groups.set(key, group);
    }
    if (row.GPU) group.gpus.add(String(row.GPU));
  }
  return [...groups.values()].map(({ row, gpus }) => ({ ...row, GPU: [...gpus].join(", ") }));
}

export function QaTestCommandsPane({ releaseId }: { releaseId: string }) {
  const { user } = useAuth();
  const [result, setResult] = useState<TestCommandsResponse | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const request = useRef({ value: 0 }).current;
  useEffect(() => {
    request.value++;
    setResult(null); setError(""); setBusy(false);
    return () => { request.value++; };
  }, [releaseId, user?.username, user?.role, request]);

  async function query() {
    if (busy || !releaseId) return;
    const id = ++request.value;
    setBusy(true); setError(""); setResult(null);
    try {
      const data = await apiGet<TestCommandsResponse>(`/api/qa/test-commands?${new URLSearchParams({
        release_id: releaseId, hpc_version: "latest",
      })}`);
      if (id === request.value) setResult(data);
    } catch (e) {
      if (id === request.value) setError(errorMessage(e));
    } finally {
      if (id === request.value) setBusy(false);
    }
  }

  return <div className="panel qa-test-commands">
    <div className="panel-head">
      <h2>测试命令</h2>
    </div>
    <div className="panel-body">
      <form className="row qa-test-command-query" onSubmit={e => { e.preventDefault(); void query(); }}>
        <button className="btn primary" type="submit" disabled={busy || !releaseId}>
          {busy ? "查询中…" : "查询测试命令"}
        </button>
        {result && <span className="qa-test-command-version" role="status">{result.hpc_version === "latest"
          ? result.hpc_versions.length
            ? `已按 App／构建分别选择最新版本；实际 hpc_version：${result.hpc_versions.join("、")}`
            : result.rows.length ? "未找到可用镜像，已显示占位符命令" : "当前发布周期没有测试命令"
          : `实际 hpc_version：${result.hpc_version}`}</span>}
      </form>
      <p className="hint mb-4">仅查询 MACA 镜像（按 App／构建取周期内最新 HPC 版本）；无可用镜像时以 {"<hpc_version>"} 占位，导出 CSV 与当前合并结果一致。</p>
      <QaChipLegend className="hint mb-0" />
      {!releaseId && <EmptyState compact title="请选择发布周期。" />}
      {busy && <p className="muted small mt-8 mb-0" role="status">正在读取 Harbor 镜像及 Gerrit 历史配置…</p>}
      {error && <Notice tone="error" className="mt-8">{error}</Notice>}
      {!!result?.errors.length && <Notice tone="error" title="以下镜像无法生成命令" className="mt-8">{result.errors.map(item =>
        <p className="small break m-0 mt-4" key={item.image}>{item.image}：{item.error}</p>)}</Notice>}
    </div>
    {result && <FlatCommandTable columns={result.columns} rows={result.rows}
      hiddenColumns={qaTestCommandsTableMetadata.hidden_columns} groupRows={groupCommandGpus}
      filename={`test_commands_${result.hpc_version}.csv`} label="测试命令" showHeading={false} showSearch={false} onRefresh={() => void query()} />}
  </div>;
}
