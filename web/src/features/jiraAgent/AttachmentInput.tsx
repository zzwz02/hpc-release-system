import { useEffect, useId, useRef, type ReactNode } from "react";
import { Notice } from "../../components/Notice";
import type { UploadLimits } from "./jiraAgentApi";
import { uploadError } from "./jiraAgentFormatters";

export function AttachmentInput({
  files,
  onChange,
  limits,
  disabled,
  children,
}: {
  files: File[];
  onChange: (files: File[]) => void;
  limits: UploadLimits | undefined;
  disabled: boolean;
  children: ReactNode;
}) {
  const input = useRef<HTMLInputElement>(null);
  const id = useId();
  const error = uploadError(files, limits);
  useEffect(() => {
    if (!files.length && input.current) input.current.value = "";
  }, [files]);
  return (
    <div>
      <div className="actions">
        <input
          ref={input}
          type="file"
          multiple
          aria-label="附加文件"
          aria-describedby={id}
          aria-invalid={Boolean(error)}
          disabled={disabled || !limits}
          onChange={(event) => onChange(Array.from(event.currentTarget.files ?? []))}
        />
        {files.length > 0 && (
          <button type="button" className="btn" disabled={disabled} onClick={() => onChange([])}>
            清除附件
          </button>
        )}
        {children}
      </div>
      <div id={id}>
        {limits && (
          <p className="muted">
            单个文件不超过 {limits.max_file_bytes / (1024 * 1024)} MB，每次最多 {limits.max_files} 个
          </p>
        )}
        {error && (
          <Notice tone="error" className="mt-6 mb-0">
            {error}
          </Notice>
        )}
      </div>
    </div>
  );
}
