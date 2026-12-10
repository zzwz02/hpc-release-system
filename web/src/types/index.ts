/**
 * Compatibility barrel re-exporting domain types split into:
 *   - web/src/types/common.ts
 *   - web/src/types/state.ts
 *   - web/src/features/<domain>/types.ts
 */
export * from "./common";
export * from "./state";
export * from "../features/admin/types";
export * from "../features/appWorkbench/types";
export * from "../features/artifacts/types";
export * from "../features/cicd/types";
export * from "../features/init/types";
export * from "../features/qa/types";
export * from "../features/wiki/types";
