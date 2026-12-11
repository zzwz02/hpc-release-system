import { describe, expect, it } from "vitest";
import { ApiError } from "../../api/http";
import { errorMessage } from "../errorMessage";

describe("errorMessage", () => {
  it("extracts message from Error and ApiError instances", () => {
    expect(errorMessage(new Error("请求超时"))).toBe("请求超时");
    expect(errorMessage(new ApiError("权限不足", { status: 403 }))).toBe("权限不足");
  });

  it("falls back when Error message is empty", () => {
    expect(errorMessage(new Error(""))).toBe("操作失败");
    expect(errorMessage(new Error(""), "自定义兜底")).toBe("自定义兜底");
  });

  it("handles string errors and empty strings", () => {
    expect(errorMessage("网络中断")).toBe("网络中断");
    expect(errorMessage("", "提交失败")).toBe("提交失败");
  });

  it("handles plain objects with string message property", () => {
    expect(errorMessage({ message: "服务不可用" })).toBe("服务不可用");
    expect(errorMessage({ message: "" }, "默认错误")).toBe("默认错误");
    expect(errorMessage({ message: 123 })).toBe("[object Object]");
  });

  it("handles null, undefined, numbers, and booleans", () => {
    expect(errorMessage(null)).toBe("操作失败");
    expect(errorMessage(undefined, "未知异常")).toBe("未知异常");
    expect(errorMessage(502)).toBe("502");
    expect(errorMessage(false)).toBe("false");
  });
});
