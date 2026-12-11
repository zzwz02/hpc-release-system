import { useState, type ReactNode } from "react";
import { EmptyState } from "../../components/EmptyState";
import { Markdown } from "../../components/Markdown";
import { toast } from "../../lib/toast";
import { ArtifactLink } from "./ArtifactPreview";
import { JiraComment } from "./JiraComment";
import {
  ACTION_REQUIRED_LABELS,
  CONCLUSION_LABELS,
  OWNERSHIP_LABELS,
  fileDownloadUrl,
  resultState,
  retryTurnDelivery,
  type AgentFile,
  type AgentResult,
  type AgentTurn,
} from "./jiraAgentApi";
import { SOURCE_LABELS, errorMessage } from "./jiraAgentFormatters";

export function CommentCard({
  body,
  result,
  publication,
}: {
  body: string;
  result?: AgentResult;
  publication?: ReactNode;
}) {
  return (
    <details
      className="jira-agent-event result jira-result-disclosure"
      data-testid="jira-agent-comment"
      open
    >
      <summary className="jira-agent-event-head">
        <strong>Jira 评论</strong>
        {result && <ResultStatus result={result} />}
        {publication}
      </summary>
      <JiraComment value={body} />
    </details>
  );
}

function ResultStatus({ result }: { result: AgentResult }) {
  const state = resultState(result.conclusion, result.action_required);
  const action = ACTION_REQUIRED_LABELS[state.action];
  return (
    <span className="pill-group">
      <span className="pill accent">{CONCLUSION_LABELS[state.conclusion] ?? state.conclusion}</span>
      {action && <span className="pill warn">{action}</span>}
    </span>
  );
}

export function ResultCard({
  result,
  files,
  pending,
  title = "本轮结论",
  showFiles = true,
  showStatus = true,
  foldEvidence = false,
  fold = false,
}: {
  result: AgentResult;
  files: AgentFile[];
  pending: boolean;
  title?: string;
  showFiles?: boolean;
  showStatus?: boolean;
  foldEvidence?: boolean;
  fold?: boolean;
}) {
  const ownership = result.ownership ?? { belongs_to_us: "", target_group: "", reasoning: "" };
  const state = resultState(result.conclusion, result.action_required);
  const handoff = state.action === "needs_handoff" && ownership.target_group?.trim();
  const reasoning = ownership.reasoning?.trim();
  const assistance = result.assistance;
  const showAssistance =
    (state.action === "needs_info" || state.action === "needs_help") &&
    assistance?.current_issue &&
    assistance.owner &&
    assistance.request;
  const showRoot =
    (state.conclusion === "root_cause_confirmed" ||
      state.conclusion === "fix_prepared" ||
      state.conclusion === "fixed_pending_review") &&
    result.root_cause;
  const showReproduction =
    state.conclusion === "cannot_reproduce" ||
    Boolean(
      result.reproduction?.reproduced ||
        result.reproduction?.environment ||
        result.reproduction?.steps?.length,
    );
  const repair = state.conclusion === "fix_prepared" || state.conclusion === "fixed_pending_review";
  const showFix = repair && result.fix?.description;
  const review =
    state.action === "needs_review"
      ? state.conclusion === "fix_prepared"
        ? "审核候选修改和现有验证结果，并确认后续验证安排。"
        : state.conclusion === "fixed_pending_review"
          ? "审核候选修改、验证证据和补丁，决定是否合入。"
          : "审核分析结论和证据。"
      : "";

  const evidence = result.evidence?.map((item, index) => (
    <div key={index}>
      <div>{item.description}</div>
      <pre className="jira-agent-output">
        {item.command ? "$ " + item.command + "\n" : ""}
        {item.result}
      </pre>
    </div>
  ));

  const Card = fold ? "details" : "div";
  const Heading = fold ? "summary" : "div";
  return (
    <Card
      className={`jira-agent-event result${fold ? " jira-result-disclosure" : ""}`}
      data-testid="jira-agent-result"
    >
      <Heading className="jira-agent-event-head">
        <strong>{pending ? "分析结论（文件交付尚未完成）" : title}</strong>
        {showStatus && <ResultStatus result={result} />}
      </Heading>
      <dl className="jira-agent-result-grid">
        <dt>问题分类</dt>
        <dd>{result.issue_category || "未分类"}</dd>
        {handoff && (
          <>
            <dt>建议接手</dt>
            <dd>{handoff}</dd>
          </>
        )}
        {(!handoff || reasoning) && (
          <>
            <dt>归属判断</dt>
            <dd>
              {handoff ? (
                reasoning
              ) : (
                <>
                  {OWNERSHIP_LABELS[ownership.belongs_to_us] ?? ownership.belongs_to_us}
                  {ownership.target_group ? "（" + ownership.target_group + "）" : ""}
                  {reasoning && <div className="muted">{reasoning}</div>}
                </>
              )}
            </dd>
          </>
        )}
        {showAssistance && (
          <>
            <dt>{state.action === "needs_info" ? "所需补充" : "所需协助"}</dt>
            <dd>
              <div>当前情况：{assistance.current_issue}</div>
              <div>提供方/处理人：{assistance.owner}</div>
              <div>
                {state.action === "needs_info" ? "需要内容" : "需要操作"}：{assistance.request}
              </div>
            </dd>
          </>
        )}
        {review && (
          <>
            <dt>待审核</dt>
            <dd>{review}</dd>
          </>
        )}
        {result.next_steps?.length > 0 && (
          <>
            <dt>下一步建议</dt>
            <dd>
              <ol>
                {result.next_steps.map((step, index) => (
                  <li key={index}>{step}</li>
                ))}
              </ol>
            </dd>
          </>
        )}
        {(result.machines_used?.length || result.machine) && (
          <>
            <dt>执行机器</dt>
            <dd>
              <code>
                {result.machines_used?.length ? result.machines_used.join("、") : result.machine}
              </code>
            </dd>
          </>
        )}
        {showRoot && (
          <>
            <dt>根因</dt>
            <dd className="jira-agent-pre">{result.root_cause}</dd>
          </>
        )}
        {showReproduction && (
          <>
            <dt>复现结果</dt>
            <dd>
              {result.reproduction?.reproduced ? "已复现" : "未复现"}
              {result.reproduction?.environment ? "（" + result.reproduction.environment + "）" : ""}
              {result.reproduction?.steps?.length > 0 && (
                <ol>
                  {result.reproduction.steps.map((step, index) => (
                    <li key={index}>
                      <code>{step}</code>
                    </li>
                  ))}
                </ol>
              )}
            </dd>
          </>
        )}
        {showFix && (
          <>
            <dt>修复说明</dt>
            <dd className="jira-agent-pre">{result.fix.description}</dd>
          </>
        )}
        {result.skills_used?.length > 0 && (
          <>
            <dt>使用的 skills</dt>
            <dd>{result.skills_used.join("、")}</dd>
          </>
        )}
      </dl>
      {showFiles && <ResultFiles result={result} files={files} section="patches" />}
      {result.summary && <Markdown value={result.summary} className="md-view jira-agent-md" />}
      {result.evidence?.length > 0 &&
        (foldEvidence ? (
          <details className="test-disclosure test-result-evidence">
            <summary>
              分析证据 <span className="muted">{result.evidence.length} 项</span>
            </summary>
            <div className="test-disclosure-body jira-agent-evidence">{evidence}</div>
          </details>
        ) : (
          <div className="jira-agent-evidence">
            <strong>证据</strong>
            {evidence}
          </div>
        ))}
      {showFiles && <ResultFiles result={result} files={files} section="artifacts" />}
    </Card>
  );
}

export function ResultFiles({
  result,
  files,
  section,
  fold = false,
  showDownload = true,
}: {
  result: AgentResult;
  files: AgentFile[];
  section?: "patches" | "artifacts";
  fold?: boolean;
  showDownload?: boolean;
}) {
  const state = resultState(result.conclusion, result.action_required);
  const repair = state.conclusion === "fix_prepared" || state.conclusion === "fixed_pending_review";
  const showFix = repair && result.fix?.description;
  const patches = repair
    ? files.filter((file) => {
        const name = (file.remote_path || file.name).toLowerCase();
        return name.endsWith(".patch") || name.endsWith(".diff");
      })
    : [];
  const artifacts = files.filter((file) => !patches.includes(file));
  const content = (
    <>
      {section !== "artifacts" && (showFix || patches.length > 0) && (
        <div className="jira-agent-patches">
          <strong>修复补丁</strong>
          {patches.length > 0 ? (
            patches.map((file) => (
              <div className="jira-agent-patch" key={file.id}>
                <div className="jira-agent-patch-head">
                  <ArtifactLink file={file} />
                  {file.downloadable && (
                    <a href={fileDownloadUrl(file.conversation_id, file.id)}>下载完整补丁</a>
                  )}
                </div>
                {file.preview ? (
                  <>
                    <pre className="jira-agent-output jira-agent-patch-preview">{file.preview}</pre>
                    {file.preview_truncated && (
                      <span className="muted">仅显示前 64 KiB，请下载完整补丁查看其余内容。</span>
                    )}
                  </>
                ) : (
                  <span className="muted">无法在网页内预览，请下载完整补丁。</span>
                )}
              </div>
            ))
          ) : (
            <span className="muted">本轮未交付 .patch/.diff 文件，当前只有修复说明。</span>
          )}
        </div>
      )}
      {section !== "patches" && artifacts.length > 0 && (
        <div className="jira-agent-artifacts">
          <strong>产物</strong>
          {artifacts.map((file) => (
            <ArtifactLink key={file.id} file={file} />
          ))}
        </div>
      )}
    </>
  );
  return (
    <>
      {showDownload && section !== "patches" && files.length > 0 && (
        <a
          className="btn sm"
          href={`/api/jira-agent/turns/${encodeURIComponent(files[0].turn_id)}/artifacts.zip`}
        >
          打包下载本轮产物（ZIP）
        </a>
      )}
      {fold ? (
        <details className="test-disclosure" key={files[0]?.turn_id}>
          <summary>
            文件列表 <span className="muted">{files.length} 个文件</span>
          </summary>
          <div className="test-disclosure-body">{content}</div>
        </details>
      ) : (
        content
      )}
    </>
  );
}

export function DeliveryEvent({
  turn,
  files = [],
  canRetry,
  onChanged,
}: {
  files?: AgentFile[];
  turn: AgentTurn | undefined;
  canRetry: boolean;
  onChanged: () => void;
}) {
  const [busy, setBusy] = useState(false);
  if (!turn?.delivery_status) return null;
  const incomplete = turn.delivery_status === "incomplete";
  const collecting = turn.delivery_status === "collecting";

  async function retry() {
    if (!turn) return;
    setBusy(true);
    try {
      const response = await retryTurnDelivery(turn.id);
      if (response.turn.delivery_status === "complete") toast.success("本轮产物已全部回收");
      else toast.error("仍有文件未收齐，请查看失败清单");
      onChanged();
    } catch (error) {
      toast.error(errorMessage(error));
      onChanged();
    } finally {
      setBusy(false);
    }
  }

  return (
    <details
      className={`jira-agent-event ${incomplete ? "error" : "result"} jira-result-disclosure`}
      data-testid="jira-agent-delivery"
      open={incomplete || collecting}
    >
      <summary className="jira-agent-event-head">
        <strong>
          {incomplete
            ? "分析已完成，交付不完整"
            : collecting
              ? "正在回收交付文件"
              : "本轮产物已全部回收"}
        </strong>
        {files.length > 0 && (
          <a
            className="btn sm"
            onClick={(event) => event.stopPropagation()}
            href={`/api/jira-agent/turns/${encodeURIComponent(turn.id)}/artifacts.zip`}
          >
            打包下载本轮产物（ZIP）
          </a>
        )}
      </summary>
      {turn.result && files.length > 0 && (
        <ResultFiles result={turn.result} files={files} showDownload={false} />
      )}
      {!incomplete && !collecting && files.length === 0 && <EmptyState compact title="本轮没有产物" />}
      {incomplete && <p>文件收齐后可手动发送 JIRA 评论。重试只回收文件，不重新运行分析。</p>}
      {(turn.delivery_errors ?? []).length > 0 && (
        <ul>
          {turn.delivery_errors.map((item, index) => (
            <li key={`${item.path}-${index}`}>
              <code>{item.path}</code>
              {item.path ? "：" : ""}
              {item.error}
            </li>
          ))}
        </ul>
      )}
      {incomplete && canRetry && (
        <button type="button" className="btn sm" disabled={busy} onClick={() => void retry()}>
          {busy ? "正在重试回收…" : "重试回收文件"}
        </button>
      )}
    </details>
  );
}

export function FilesPanel({ files }: { files: AgentFile[] }) {
  return (
    <details className="panel jira-agent-files">
      <summary className="panel-head">
        <strong>文件</strong> <span className="muted">{files.length}</span>
      </summary>
      <div className="panel-body">
        <table>
          <tbody>
            {files.map((file) => (
              <tr key={file.id}>
                <td>{SOURCE_LABELS[file.source]}</td>
                <td>
                  {file.downloadable ? (
                    <a href={fileDownloadUrl(file.conversation_id, file.id)}>{file.name}</a>
                  ) : (
                    file.name
                  )}
                </td>
                <td className="muted">{file.remote_path}</td>
                <td className="muted">{file.size} 字节</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </details>
  );
}
