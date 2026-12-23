import { expect, it } from "vitest";
import { caseMatches, comparison, summary, type Item } from "../domain";

const item: Item = {
  chip: "C500",
  case: "one",
  alias: "u",
  platform: "ub20",
  target: "release",
  resource: "",
  ecc: "ON",
};

it("keeps a failed 7/7 red while counting each case once", () => {
  const items = Array.from({ length: 7 }, (_, i) => ({
    ...item,
    case: "test" + i,
    cicd: "Failed",
    mysql: "Failed",
  }));
  expect(summary(items)).toEqual({
    severity: "bad",
    results: 7,
    errors: 7,
    notes: ["单卡失败 7 项"],
  });
  expect(
    summary(items.map((i) => ({ ...i, cicd: "Passed", mysql: "Passed" })))
      .severity,
  ).toBe("ok");
});
it("distinguishes a timeout from a missing independent 8-card trigger", () => {
  const results = summary([
    { ...item, cicd: "Timeout", mysql: "Timeout" },
    { ...item, resource: "host_1x8", missing: "未发现启动记录" },
  ]);
  expect(results).toEqual({
    severity: "bad",
    results: 1,
    errors: 1,
    notes: ["单卡超时", "缺 8 卡"],
  });
  expect(summary([{ ...item, missing: "未发现启动记录" }]).notes).toEqual([
    "无启动记录",
  ]);
  expect(summary([{ ...item, mysql: "Aborted" }])).toMatchObject({
    severity: "warn",
    results: 1,
    errors: 1,
  });
});
it("separates missing reports from different outcomes", () => {
  const db = { ...item, mysql: "Passed" };
  const conflict = { ...db, cicd: "Failed" };
  expect(comparison(db)).toBe("database");
  expect(comparison({ ...item, cicd: "Passed" })).toBe("workbench");
  expect(comparison({ ...db, cicd: "passed" })).toBe("");
  expect(comparison(conflict)).toBe("conflict");
  expect(comparison(item)).toBe("");
  expect(comparison({ ...item, cicd: "Passed" }, false)).toBe("");
  expect(caseMatches(conflict, "workbench", true)).toBe(false);
  expect(caseMatches(conflict, "conflict", true)).toBe(true);
  expect(summary([conflict])).toMatchObject({
    severity: "bad",
    errors: 1,
    results: 1,
  });
});

it("does not turn a task-level abort into a terminal case", () => {
  const value = summary([
    {
      ...item,
      resource: "host_1x8",
      task_aborted: true,
      missing: "任务已中止，未收到用例结果",
    },
  ]);
  expect(value).toMatchObject({
    results: 0,
    errors: 0,
    severity: "warn",
    notes: ["8 卡任务中止"],
  });
});
