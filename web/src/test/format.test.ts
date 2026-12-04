import { describe, expect, it } from "vitest";
import { ago, duration, humanize, num, pct, usd } from "../lib/format";

describe("format", () => {
  it("renders missing values as a dash, never as zero", () => {
    expect(num(null)).toBe("—");
    expect(usd(undefined)).toBe("—");
    expect(pct(null)).toBe("—");
    expect(duration(null)).toBe("—");
    expect(ago(null)).toBe("—");
  });
  it("formats numbers, money and percentages", () => {
    expect(num(12345)).toBe("12,345");
    expect(num(3.14159, 2)).toBe("3.14");
    expect(usd(0)).toBe("$0");
    expect(usd(0.0042)).toBe("$0.0042");
    expect(usd(1.5)).toBe("$1.50");
    expect(pct(0.256)).toBe("26%");
  });
  it("formats durations", () => {
    expect(duration(4.2)).toBe("4.2s");
    expect(duration(95)).toBe("1m 35s");
    expect(duration(3 * 3600 + 120)).toBe("3h 2m");
    expect(duration(3 * 86400)).toBe("3d 0h");
  });
  it("formats relative times in both directions", () => {
    const now = Date.parse("2026-12-04T12:00:00Z");
    expect(ago("2026-12-04T11:58:00Z", now)).toBe("2m ago");
    expect(ago("2026-12-04T15:00:00Z", now)).toBe("in 3h");
    expect(ago(now / 1000 - 10, now)).toBe("just now");
  });
  it("humanizes enum values", () => {
    expect(humanize("HUMAN_VERIFICATION_REQUIRED")).toBe("Human verification required");
    expect(humanize("dry_run_ok")).toBe("Dry run ok");
    expect(humanize("llm_band_high")).toBe("LLM band high");
    expect(humanize("us_citizen")).toBe("US citizen");
  });
});
