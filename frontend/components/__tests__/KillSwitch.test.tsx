import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { KillSwitch } from "../KillSwitch";
import { postJson } from "@/lib/api";

vi.mock("@/lib/api", () => ({ postJson: vi.fn() }));
vi.mock("swr", () => ({ mutate: vi.fn() }));

async function holdToActivate() {
  fireEvent.mouseDown(screen.getByRole("button"));
  await act(async () => {
    await vi.advanceTimersByTimeAsync(1600);
  });
}

describe("KillSwitch", () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });
  afterEach(() => {
    vi.useRealTimers();
  });

  it("keeps naming positions that are still open", async () => {
    vi.mocked(postJson).mockResolvedValue({ ok: true, closed: 1, still_open: ["ETH/USDT LONG"] });
    render(<KillSwitch />);
    await holdToActivate();
    expect(screen.getByRole("status").textContent).toBe("1 POSITION CLOSED");

    await act(async () => {
      await vi.advanceTimersByTimeAsync(10_000);
    });
    expect(screen.getByRole("alert").textContent).toContain("STILL OPEN: ETH/USDT LONG");
  });

  it("shows no warning when everything closed", async () => {
    vi.mocked(postJson).mockResolvedValue({ ok: true, closed: 2, still_open: [] });
    render(<KillSwitch />);
    await holdToActivate();
    expect(screen.getByRole("status").textContent).toBe("2 POSITIONS CLOSED");
    expect(screen.queryByRole("alert")).toBeNull();
  });
});
