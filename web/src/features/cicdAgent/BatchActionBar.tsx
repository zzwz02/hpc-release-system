import { FileSearch, RotateCcw, Trash2, X } from "lucide-react";
import { Notice } from "../../components/Notice";
import type {
  FailureBatchLifecycleResponse,
  FailureLifecycleAction,
  FailureRecordListItem,
} from "./cicdAgentApi";

interface BatchActionBarProps {
  isRm: boolean;
  isTrashed: boolean;
  checkedRecords: FailureRecordListItem[];
  batchResult: (FailureBatchLifecycleResponse & { action: FailureLifecycleAction }) | null;
  onOpenRules: (records: FailureRecordListItem[]) => void;
  onOpenLifecycle: (action: FailureLifecycleAction, records: FailureRecordListItem[], batch: boolean) => void;
  onClearChecked: () => void;
  onDismissResult: () => void;
}

export function BatchActionBar({
  isRm,
  isTrashed,
  checkedRecords,
  batchResult,
  onOpenRules,
  onOpenLifecycle,
  onClearChecked,
  onDismissResult,
}: BatchActionBarProps) {
  return (
    <>
      <div className="cicd-agent-batch-toolbar">
        <span className="muted small">已选 {checkedRecords.length} 条</span>
        {!isTrashed && (
          <button
            type="button"
            className="btn sm"
            disabled={!checkedRecords.length}
            onClick={() => onOpenRules(checkedRecords)}
          >
            <FileSearch size={14} />
            {isRm ? "故障规则 / 批量应用" : "上报 JIRA 故障 / 我的规则"}
          </button>
        )}
        {isRm && (isTrashed ? (
          <>
            <button
              type="button"
              className="btn sm"
              disabled={!checkedRecords.length}
              onClick={() => onOpenLifecycle("restore", checkedRecords, true)}
            >
              <RotateCcw size={14} aria-hidden="true" />
              批量恢复
            </button>
            <button
              type="button"
              className="btn sm"
              disabled={!checkedRecords.length}
              onClick={() => onOpenLifecycle("purge", checkedRecords, true)}
            >
              <Trash2 size={14} aria-hidden="true" />
              批量彻底删除
            </button>
          </>
        ) : (
          <button
            type="button"
            className="btn sm"
            disabled={!checkedRecords.length}
            onClick={() => onOpenLifecycle("trash", checkedRecords, true)}
          >
            <Trash2 size={14} aria-hidden="true" />
            批量删除
          </button>
        ))}
        {checkedRecords.length > 0 && (
          <button
            type="button"
            className="btn sm"
            title="取消选择"
            aria-label="取消选择"
            onClick={onClearChecked}
          >
            <X size={14} aria-hidden="true" />
          </button>
        )}
      </div>
      {isRm && batchResult && (
        <Notice
          tone={batchResult.failed > 0 ? "warn" : "ok"}
          role="status"
          className="cicd-agent-batch-result"
          actions={
            <button
              type="button"
              className="btn sm"
              title="关闭操作结果"
              aria-label="关闭操作结果"
              onClick={onDismissResult}
            >
              <X size={14} aria-hidden="true" />
            </button>
          }
        >
          <div>
            批量{({ trash: "移入回收站", restore: "恢复", purge: "彻底删除" })[batchResult.action]}：
            成功 {batchResult.succeeded} 条，未完成 {batchResult.failed} 条
          </div>
          {batchResult.failed > 0 && (
            <ul>
              {batchResult.results
                .filter((item) => !item.success)
                .map((item) => (
                  <li key={item.id}>
                    #{item.id}：{item.error || "处理失败，请刷新后重试"}
                  </li>
                ))}
            </ul>
          )}
        </Notice>
      )}
    </>
  );
}
