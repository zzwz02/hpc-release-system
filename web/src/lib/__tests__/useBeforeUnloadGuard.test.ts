import { renderHook } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { useBeforeUnloadGuard } from "../useBeforeUnloadGuard";

describe("useBeforeUnloadGuard", () => {
  it("attaches beforeunload listener only when dirty is true and removes it on cleanup", () => {
    const addSpy = vi.spyOn(window, "addEventListener");
    const removeSpy = vi.spyOn(window, "removeEventListener");

    const { rerender, unmount } = renderHook(
      ({ dirty }: { dirty: boolean }) => useBeforeUnloadGuard(dirty),
      { initialProps: { dirty: false } },
    );

    expect(addSpy).not.toHaveBeenCalledWith("beforeunload", expect.any(Function));

    rerender({ dirty: true });
    expect(addSpy).toHaveBeenCalledWith("beforeunload", expect.any(Function));

    const event = new Event("beforeunload", { cancelable: true }) as BeforeUnloadEvent;
    const preventSpy = vi.spyOn(event, "preventDefault");
    window.dispatchEvent(event);
    expect(preventSpy).toHaveBeenCalledTimes(1);

    rerender({ dirty: false });
    expect(removeSpy).toHaveBeenCalledWith("beforeunload", expect.any(Function));

    rerender({ dirty: true });
    unmount();
    expect(removeSpy).toHaveBeenCalledTimes(2);

    addSpy.mockRestore();
    removeSpy.mockRestore();
  });
});
