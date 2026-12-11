/**
 * Extract a human-readable error message from unknown thrown values.
 */
export function errorMessage(error: unknown, fallback = "操作失败"): string {
  if (error instanceof Error) return error.message || fallback;
  if (typeof error === "string") return error || fallback;
  if (
    error
    && typeof error === "object"
    && "message" in error
    && typeof (error as { message?: unknown }).message === "string"
  ) {
    return (error as { message: string }).message || fallback;
  }
  return error == null ? fallback : String(error);
}
