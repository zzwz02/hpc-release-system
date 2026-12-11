import { EmptyState } from "../../components/EmptyState";
import { Markdown } from "../../components/Markdown";
import { Notice } from "../../components/Notice";
import { CommentPublication } from "./CommentPublication";
import {
  CommentCard,
  DeliveryEvent,
  FilesPanel,
  ResultCard,
  ResultFiles,
} from "./ConversationResultCard";
import type {
  AgentEvent,
  AgentFile,
  AgentResult,
  AgentTurn,
  ConversationState,
  ExecutionTargetResult,
} from "./jiraAgentApi";
import { errorMessage, groupProcessTimeline, groupTimeline } from "./jiraAgentFormatters";
import { TurnComposer } from "./TurnComposer";
import { useConversationTimeline } from "./useJiraAgentConversation";

const MODE_LABELS: Record<string, string> = {
  handover: "交单",
  steer: "运行中补充，已直接发给 agent",
  merged: "已合并到排队中的这一轮",
  queued: "新一轮已排队",
};

export function ConversationTimeline({
  id,
  onChanged,
  testing,
}: {
  id: string;
  onChanged: () => void;
  testing?: { processOpen: boolean; onProcessToggle: (open: boolean) => void };
}) {
  const { detailQuery, detail, conversation, events, active, turnsById } = useConversationTimeline(
    id,
    onChanged,
    testing ? "always" : false,
  );

  if (detailQuery.isError) {
    return (
      <div className="panel panel-body">
        <Notice tone="error" className="mb-0">加载对话失败：{errorMessage(detailQuery.error)}</Notice>
      </div>
    );
  }
  if (!detail || !conversation) {
    return (
      <div className="panel">
        <EmptyState compact title="加载中..." />
      </div>
    );
  }

  const timelineEvents = (events.length ? events : detail.events).filter(
    (event) => !event.item_id.startsWith("result-tool:"),
  );
  const nativeSessionLink = conversation.opencode_session_url && (
    <div className="actions">
      <a
        className="btn sm"
        href={conversation.opencode_session_url}
        target="_blank"
        rel="noopener noreferrer"
        title="在新标签页查看此任务的 OpenCode 对话"
      >
        在 OpenCode 中查看
      </a>
    </div>
  );
  const latestTurn = conversation.latest_turn;
  const pendingTurn =
    ["queued", "running"].includes(conversation.state) &&
    !timelineEvents.some((event) => event.turn_id === latestTurn?.id && event.kind === "result")
      ? latestTurn ?? undefined
      : undefined;
  const timelineItems = testing
    ? groupTimeline(
        timelineEvents.filter((event) => !["result", "delivery", "jira_comment"].includes(event.kind)),
      )
    : groupProcessTimeline(
        timelineEvents.filter((event) => event.kind !== "jira_comment"),
        pendingTurn,
      );
  let lastTurnId = "";
  const timeline = (
    <div className="panel">
      <div className="panel-body jira-agent-timeline" data-testid="jira-agent-timeline">
        {timelineItems.map((item, index) => {
          const turn = turnsById.get(item.turnId);
          const separator = item.turnId && item.turnId !== lastTurnId && turn;
          if (item.turnId) lastTurnId = item.turnId;
          return (
            <div key={item.key}>
              {separator && <TurnSeparator turn={turn} />}
              {item.kind === "process" ? (
                <ProcessGroup
                  events={item.events}
                  state={
                    pendingTurn?.id === item.turnId && index === timelineItems.length - 1
                      ? conversation.state
                      : undefined
                  }
                  phase={conversation.phase}
                />
              ) : item.kind === "tools" ? (
                <ToolGroup events={item.events} />
              ) : (
                <EventRow
                  event={item.events[0]}
                  turn={turn}
                  files={detail.files}
                  canWrite={conversation.can_write}
                  browseUrl={conversation.browse_url}
                  canRetry={
                    (conversation.can_write || conversation.source_kind === "test") &&
                    conversation.latest_turn?.id === item.turnId
                  }
                  onChanged={onChanged}
                />
              )}
            </div>
          );
        })}
        {timelineItems.length === 0 && <EmptyState compact title="暂无记录" />}
      </div>
    </div>
  );
  if (testing) {
    const turn = conversation.latest_turn ?? detail.turns.at(-1);
    const event = [...timelineEvents]
      .reverse()
      .find((item) => item.kind === "result" && item.turn_id === turn?.id);
    const result = turn?.result ?? (event?.payload as unknown as AgentResult | undefined);
    const files = detail.files.filter(
      (file) => file.turn_id === turn?.id && file.source === "artifact",
    );
    const inputs = detail.files.filter((file) => file.direction === "input");
    const pending =
      turn?.delivery_status === "collecting" || turn?.delivery_status === "incomplete";
    const preparation = [...timelineEvents]
      .reverse()
      .find(
        (item) =>
          item.turn_id === turn?.id &&
          item.kind === "status" &&
          item.payload.phase === "preparing",
      );
    const pendingText =
      conversation.state === "queued"
        ? "测试排队中，尚未开始执行。"
        : conversation.phase === "preparing"
          ? String(preparation?.payload.text ?? "正在准备测试环境和输入文件。")
          : conversation.phase === "starting"
            ? "测试准备完成，正在启动模型。"
            : "agent 正在处理，尚未生成结论。";
    return (
      <div className="test-conversation">
        {nativeSessionLink}
        {turn?.comment_body && (
          <CommentCard key={`comment-${turn.id}`} body={turn.comment_body} result={result} />
        )}
        {result ? (
          <ResultCard
            key={`result-${turn?.id}`}
            title="分析结论"
            result={result}
            files={files}
            pending={pending}
            showFiles={false}
            showStatus={!turn?.comment_body}
            foldEvidence
            fold
          />
        ) : (
          <p className="muted" role="status">
            {active ? pendingText : "本次测试没有生成分析结论。"}
          </p>
        )}
        {pending && (
          <DeliveryEvent
            turn={turn}
            canRetry={conversation.can_write || conversation.source_kind === "test"}
            onChanged={onChanged}
          />
        )}
        {result && (
          <section className="test-delivery">
            <h3>交付文件</h3>
            {files.length > 0 && <ResultFiles result={result} files={files} fold />}
            {files.length === 0 && (
              <p className="muted">{pending ? "交付文件尚未收齐。" : "本次未交付文件。"}</p>
            )}
          </section>
        )}
        <details
          className="test-process"
          open={testing.processOpen}
          onToggle={(event) => testing.onProcessToggle(event.currentTarget.open)}
        >
          <summary>
            agent 处理过程 <span className="muted">对话、命令和执行记录</span>
          </summary>
          {timeline}
          {inputs.length > 0 && <FilesPanel files={inputs} />}
        </details>
      </div>
    );
  }
  return (
    <>
      {nativeSessionLink}
      {timeline}
      {conversation.can_write && (
        <TurnComposer conversation={conversation} limits={detail.upload_limits} onSent={onChanged} />
      )}
    </>
  );
}

function TurnSeparator({ turn }: { turn: AgentTurn }) {
  const label = turn.trigger === "handover" ? "交单" : "补充要求";
  return (
    <div className="jira-agent-turn-separator">
      <span>
        第 {turn.seq} 轮 · {label} · {turn.created_by} · {turn.created_at}
      </span>
    </div>
  );
}

function ProcessGroup({
  events,
  state,
  phase,
}: {
  events: AgentEvent[];
  state?: ConversationState;
  phase: string;
}) {
  const label =
    state === "queued"
      ? "排队中"
      : state === "running"
        ? phase === "recovering"
          ? "正在恢复连接"
          : phase === "finishing"
            ? "正在整理结果"
            : "正在思考"
        : "处理过程";
  return (
    <details className="jira-agent-event jira-agent-process" data-testid="jira-agent-process">
      <summary>
        <span className={state ? "jira-agent-process-active" : ""} aria-live="polite">
          {label}
        </span>
        <span className="muted jira-agent-process-expand">展开查看过程</span>
        <span className="muted jira-agent-process-collapse">收起过程</span>
      </summary>
      <div className="jira-agent-process-body">
        {groupTimeline(events).map((item) =>
          item.kind === "tools" ? (
            <ToolGroup key={item.key} events={item.events} />
          ) : (
            <EventRow
              key={item.key}
              event={item.events[0]}
              turn={undefined}
              files={[]}
              canWrite={false}
              canRetry={false}
              onChanged={() => undefined}
            />
          ),
        )}
        {events.length === 0 && <p className="muted">正在等待执行记录…</p>}
      </div>
    </details>
  );
}

function ToolGroup({ events }: { events: AgentEvent[] }) {
  const count = (kind: string) => events.filter((event) => event.kind === kind).length;
  const commands = events.filter((event) => event.kind === "command");
  const running = commands.filter((event) => event.payload.status === "inProgress").length;
  const nonZero = commands.filter(
    (event) => event.payload.status !== "inProgress" && event.payload.exit_code !== 0,
  ).length;
  const lastCommand = commands[commands.length - 1];
  const parts = [
    commands.length ? `${commands.length} 条命令` : "",
    count("file_change") ? `${count("file_change")} 次文件修改` : "",
    count("tool") ? `${count("tool")} 次其他工具` : "",
    count("reasoning") ? `${count("reasoning")} 段思考摘要` : "",
  ].filter(Boolean);

  return (
    <details className="jira-agent-event tool-group" data-testid="jira-agent-tool-group">
      <summary>
        <span>工具调用 · {parts.join(" · ")}</span>
        {running > 0 && <span className="pill warn">执行中</span>}
        {nonZero > 0 && <span className="pill bad">{nonZero} 条非 0 退出</span>}
        {lastCommand && (
          <code className="jira-agent-command jira-agent-tool-group-last">
            $ {String(lastCommand.payload.command ?? "")}
          </code>
        )}
      </summary>
      <div className="jira-agent-tool-group-body">
        {events.map((event) => (
          <EventRow
            key={event.id}
            event={event}
            turn={undefined}
            files={[]}
            canWrite={false}
            canRetry={false}
            onChanged={() => undefined}
          />
        ))}
      </div>
    </details>
  );
}

function EventRow({
  event,
  turn,
  files,
  canWrite,
  browseUrl = "",
  canRetry,
  onChanged,
}: {
  event: AgentEvent;
  turn: AgentTurn | undefined;
  files: AgentFile[];
  canWrite: boolean;
  browseUrl?: string;
  canRetry: boolean;
  onChanged: () => void;
}) {
  const payload = event.payload;
  const text = typeof payload.text === "string" ? payload.text : "";
  switch (event.kind) {
    case "user_message": {
      const attached = Array.isArray(payload.files) ? (payload.files as string[]) : [];
      return (
        <div className="jira-agent-event user">
          <div className="jira-agent-event-head">
            <strong>{String(payload.author ?? "")}</strong>
            <span className="muted">
              {MODE_LABELS[String(payload.mode)] ?? ""} · {event.created_at}
            </span>
          </div>
          {text && <div className="jira-agent-pre">{text}</div>}
          {attached.length > 0 && <div className="muted">附件：{attached.join("、")}</div>}
        </div>
      );
    }
    case "agent_message":
      return (
        <div className="jira-agent-event agent">
          <div className="jira-agent-event-head">
            <strong>agent</strong>
            <span className="muted">{event.created_at}</span>
          </div>
          <Markdown value={text} className="md-view jira-agent-md" />
        </div>
      );
    case "reasoning":
      return (
        <details className="jira-agent-event reasoning">
          <summary className="muted">思考摘要</summary>
          <div className="jira-agent-pre">{text}</div>
        </details>
      );
    case "command":
      return <CommandEvent event={event} />;
    case "file_change": {
      const changes = Array.isArray(payload.changes)
        ? (payload.changes as { path: string; kind: string; diff: string }[])
        : [];
      return (
        <details className="jira-agent-event tool">
          <summary>
            修改文件：{changes.map((change) => change.path).join("、")}{" "}
            <span className="muted">{String(payload.status ?? "")}</span>
          </summary>
          {changes.map((change) => (
            <pre key={change.path} className="jira-agent-output">
              {change.diff}
            </pre>
          ))}
        </details>
      );
    }
    case "tool":
      return (
        <details className="jira-agent-event tool">
          <summary>工具调用：{String(payload.type ?? "")}</summary>
          <pre className="jira-agent-output">{String(payload.detail ?? "")}</pre>
        </details>
      );
    case "environment_check": {
      const checks = (Array.isArray(payload.results)
        ? payload.results
        : []) as ExecutionTargetResult[];
      return (
        <details className="jira-agent-event">
          <summary>执行环境复核 · {checks.length} 台机器</summary>
          {checks.map((check) => (
            <p key={check.target}>
              <code>{check.target}</code> · SSH：{check.ssh.message}
              {check.dataset.status !== "skipped" && <> · 数据：{check.dataset.message}</>}
            </p>
          ))}
        </details>
      );
    }
    case "result": {
      const result = payload as unknown as AgentResult;
      return (
        <div className="jira-agent-result-group">
          {turn && (turn.comment_body || turn.status === "completed") && (
            <CommentCard
              body={turn.comment_body}
              result={result}
              publication={
                <CommentPublication
                  turn={turn}
                  files={files}
                  browseUrl={browseUrl}
                  canWrite={canWrite}
                  onChanged={onChanged}
                />
              }
            />
          )}
          <ResultCard
            result={result}
            files={files.filter((f) => f.turn_id === event.turn_id && f.source === "artifact")}
            pending={turn?.delivery_status === "incomplete" || turn?.delivery_status === "collecting"}
            showFiles={false}
            showStatus={!turn?.comment_body}
            foldEvidence
            fold
          />
        </div>
      );
    }
    case "delivery":
      return (
        <DeliveryEvent
          turn={turn}
          files={files.filter((f) => f.turn_id === event.turn_id && f.source === "artifact")}
          canRetry={canRetry}
          onChanged={onChanged}
        />
      );
    case "error":
      return <div className="jira-agent-event error">{text || "错误"}</div>;
    default:
      return (
        <div className="jira-agent-event status muted">
          {text} <span>· {event.created_at}</span>
        </div>
      );
  }
}

function CommandEvent({ event }: { event: AgentEvent }) {
  const payload = event.payload;
  const status = String(payload.status ?? "");
  const exitCode = payload.exit_code as number | null | undefined;
  let tone = "warn";
  let label = "执行中";
  if (status !== "inProgress") {
    tone = exitCode === 0 ? "ok" : "bad";
    label = exitCode == null ? status : `exit ${exitCode}`;
  }
  const duration =
    typeof payload.duration_ms === "number"
      ? ` · ${(payload.duration_ms / 1000).toFixed(1)}s`
      : "";
  return (
    <details className="jira-agent-event command">
      <summary>
        <code className="jira-agent-command">$ {String(payload.command ?? "")}</code>
        <span className={`pill ${tone}`}>{label}</span>
        <span className="muted">{duration}</span>
      </summary>
      {payload.cwd ? <div className="muted">cwd: {String(payload.cwd)}</div> : null}
      <pre className="jira-agent-output">{String(payload.output ?? "") || "（无输出）"}</pre>
    </details>
  );
}
