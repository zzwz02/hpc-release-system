import { useState } from "react";
import { Markdown } from "../../components/Markdown";
import type { LearningProposal } from "./jiraLearningApi";

export function LearningChanges({ proposal }: { proposal: LearningProposal }) {
  const [selected, setSelected] = useState("");
  const [full, setFull] = useState(false);
  const files = proposal.files || [];
  const file = files.find(item => item.path === selected) || files[0];
  const blocks = proposal.patch_text.split(/(?=^diff --git )/m).filter(Boolean);
  const patch = file && files.length > 1
    ? blocks.find(block => block.startsWith(`diff --git a/${file.path} b/${file.path}\n`)) || ""
    : proposal.patch_text;
  const lines = patch.trimEnd().split("\n");
  const start = lines.findIndex(line => line.startsWith("@@"));
  function download() {
    const header = `# Skill proposal\n# Base: ${proposal.base_commit || "unknown"} (${proposal.repository_ref || ""})\n`;
    const url = URL.createObjectURL(new Blob([header, proposal.patch_text], { type: "text/x-diff;charset=utf-8" }));
    const link = document.createElement("a"); link.href = url; link.download = `${proposal.id}.patch`; link.click(); URL.revokeObjectURL(url);
  }
  return <section className="learning-changes" aria-label="修改内容">
    <header className="learning-changes-heading">
      <div><h4>修改内容{files.length > 1 && <span className="muted"> · {files.length} 个文件</span>}</h4>
        <p className="muted" title={proposal.base_commit}>本次学习基线 → 修改后</p></div>
      <button className="btn sm" onClick={download}>下载补丁</button>
    </header>
    <div className="learning-file-list" aria-label="修改文件">
      {files.length > 1 ? files.map(item => <button key={item.path} aria-pressed={file?.path === item.path} title={item.path}
        onClick={() => { setSelected(item.path); setFull(false); }}>
        <span className={`learning-file-kind ${item.previous_text === null ? "added" : ""}`}>{item.previous_text === null ? "新增" : "修改"}</span>
        <code>{item.path.replace(/^\.agents\/skills\//, "")}</code>
      </button>) : <div className="learning-single-file"><span className={`learning-file-kind ${file?.previous_text === null ? "added" : ""}`}>{file?.previous_text === null ? "新增" : "修改"}</span><code title={file?.path || proposal.target_path}>{(file?.path || proposal.target_path || "文件修改").replace(/^\.agents\/skills\//, "")}</code></div>}
    </div>
    <div className="learning-file-toolbar">
      <div className="learning-view-switch" role="group" aria-label="文件内容">
        <button aria-pressed={!full} onClick={() => setFull(false)}>差异</button>
        {file && <button aria-pressed={full} onClick={() => setFull(true)}>修改后全文</button>}
      </div>
      {!full && <span className="learning-diff-key"><span className="removed">− 删除</span><span className="added">+ 新增</span></span>}
    </div>
    <div className="learning-file-body" tabIndex={0} aria-label={full ? "修改后全文" : "文件差异"}>
      {full && file ? <Markdown value={file.updated_text} /> : patch ? <pre>{lines.slice(Math.max(start, 0)).map((line, index) => <span key={index}
        className={line.startsWith("@@") ? "hunk" : line.startsWith("+") ? "added" : line.startsWith("-") ? "removed" : ""}>
        {line.startsWith("@@") ? line.replace(/^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@/, "原文 $1 行 · 修改后 $2 行") : line}{"\n"}
      </span>)}</pre> : <p className="muted">未找到该文件的差异，可查看修改后全文或下载补丁核对。</p>}
    </div>
  </section>;
}
