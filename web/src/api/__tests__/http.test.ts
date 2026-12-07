/**
 * Tests for api/http.ts — the core fetch wrapper.
 *
 * Uses vitest + jsdom; fetch is provided by jsdom/undici.
 * All tests mock global.fetch to avoid any real network calls.
 */
import { describe, it, expect, vi, beforeEach } from "vitest";
import {
  ApiError,
  apiFetch,
  apiPost,
  apiPostNdjson,
  apiGet,
  apiGetText,
  apiGetBlob,
  register401Handler,
} from "../http";

// Helper to create a mock Response
function mockResponse(
  body: unknown,
  status = 200,
): Response {
  const json = JSON.stringify(body);
  return new Response(json, {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

describe("apiFetch", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it("returns parsed JSON on 200 ok", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(mockResponse({ foo: "bar" })));
    const result = await apiFetch<{ foo: string }>("/api/foo");
    expect(result.foo).toBe("bar");
  });

  it("always sends credentials: include", async () => {
    const fetchMock = vi.fn().mockResolvedValue(mockResponse({}));
    vi.stubGlobal("fetch", fetchMock);
    await apiFetch("/api/foo");
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/foo",
      expect.objectContaining({ credentials: "include" }),
    );
  });

  it("throws on backend error envelope {ok:false,error:'msg'}", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(mockResponse({ ok: false, error: "不允许" }, 400)),
    );
    await expect(apiFetch("/api/foo")).rejects.toThrow("不允许");
  });

  it("throws on non-ok response with no envelope", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(new Response(null, { status: 500, statusText: "Internal Server Error" })),
    );
    await expect(apiFetch("/api/foo")).rejects.toThrow();
  });

  it("calls registered 401 handler and throws on 401", async () => {
    const handler = vi.fn();
    register401Handler(handler);

    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        mockResponse({ error: "未登录" }, 401),
      ),
    );

    await expect(apiFetch("/api/foo")).rejects.toThrow("未登录");
    expect(handler).toHaveBeenCalledOnce();

    // Restore to no-op to avoid polluting other tests
    register401Handler(() => {});
  });

  it("does not call 401 handler on 400", async () => {
    const handler = vi.fn();
    register401Handler(handler);

    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(mockResponse({ error: "bad request" }, 400)),
    );

    await expect(apiFetch("/api/foo")).rejects.toThrow("bad request");
    expect(handler).not.toHaveBeenCalled();

    register401Handler(() => {});
  });

  it("falls back to empty object when JSON parse fails", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(new Response("not json", { status: 200 })),
    );
    // An empty parsed body with res.ok=true and no .error should return {}
    const result = await apiFetch("/api/foo");
    expect(result).toEqual({});
  });
});

describe("apiPost", () => {
  it("sends POST with JSON body", async () => {
    const fetchMock = vi.fn().mockResolvedValue(mockResponse({ ok: true }));
    vi.stubGlobal("fetch", fetchMock);
    await apiPost("/api/login", { username: "u", password: "p" });
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/login",
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify({ username: "u", password: "p" }),
      }),
    );
  });
});

describe("apiPostNdjson", () => {
  it("parses NDJSON across arbitrary response chunks", async () => {
    const encoder = new TextEncoder();
    const stream = new ReadableStream<Uint8Array>({
      start(controller) {
        controller.enqueue(encoder.encode('{"type":"start","total":2}\n{"type":"it'));
        controller.enqueue(encoder.encode('em","app_id":"a","ok":true}\n'));
        controller.enqueue(encoder.encode('{"type":"complete","total":2}'));
        controller.close();
      },
    });
    const fetchMock = vi.fn().mockResolvedValue(new Response(stream, {
      status: 200,
      headers: { "Content-Type": "application/x-ndjson" },
    }));
    vi.stubGlobal("fetch", fetchMock);
    const events: Array<Record<string, unknown>> = [];

    await apiPostNdjson<Record<string, unknown>>(
      "/api/apps/app-info/fetch-all",
      { release_id: "rel-1" },
      (event) => events.push(event),
    );

    expect(events.map((event) => event.type)).toEqual(["start", "item", "complete"]);
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/apps/app-info/fetch-all",
      expect.objectContaining({
        method: "POST",
        credentials: "include",
        headers: expect.objectContaining({ Accept: "application/x-ndjson" }),
      }),
    );
  });

  it("uses a JSON preflight error from a non-OK response", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(mockResponse({ ok: false, error: "Release 已锁定" }, 400)),
    );
    await expect(apiPostNdjson("/api/apps/app-info/fetch-all", {}, vi.fn()))
      .rejects.toThrow("Release 已锁定");
  });
});

describe("apiGet", () => {
  it("sends GET", async () => {
    const fetchMock = vi.fn().mockResolvedValue(mockResponse({ data: 1 }));
    vi.stubGlobal("fetch", fetchMock);
    const result = await apiGet<{ data: number }>("/api/state");
    expect(result.data).toBe(1);
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/state",
      expect.objectContaining({ credentials: "include" }),
    );
  });
});

describe("ApiError envelope handling", () => {
  it("preserves error message, code, requestId, and status on normalized error envelope", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        mockResponse(
          { ok: false, error: "无权限", code: "forbidden", request_id: "req-123" },
          403,
        ),
      ),
    );
    await expect(apiFetch("/api/state")).rejects.toMatchObject({
      name: "ApiError",
      message: "无权限",
      code: "forbidden",
      requestId: "req-123",
      status: 403,
    });
  });

  it("throws ApiError when response has ok: false even with HTTP 200", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        mockResponse({ ok: false, error: "校验失败", code: "validation_error" }, 200),
      ),
    );
    await expect(apiFetch("/api/state")).rejects.toBeInstanceOf(ApiError);
  });

  it("parses JSON error envelope in apiGetText and apiGetBlob", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        mockResponse({ ok: false, error: "不存在", code: "not_found", request_id: "req-404" }, 404),
      ),
    );
    await expect(apiGetText("/api/artifacts/test-scope.csv")).rejects.toMatchObject({
      message: "不存在",
      code: "not_found",
      requestId: "req-404",
      status: 404,
    });

    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        mockResponse({ ok: false, error: "导出失败", code: "bad_request", request_id: "req-400" }, 400),
      ),
    );
    await expect(apiGetBlob("/api/qa/test-results/export")).rejects.toMatchObject({
      message: "导出失败",
      code: "bad_request",
      requestId: "req-400",
      status: 400,
    });
  });
});
