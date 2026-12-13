import { render } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { Status } from "../components/kit";

const glyph = (c: HTMLElement) => c.querySelector("svg");

describe("Status", () => {
  it("distinguishes prepared, queued, confirmed and unconfirmed by shape and words, not colour alone", () => {
    const shapes = new Set<string>();
    for (const [s, label] of [["dry_run_ok", "Filled · not submitted"], ["queued_auto", "Queued"],
      ["submitted", "Submitted"], ["submit_uncertain", "Unconfirmed"]] as const) {
      const { container, unmount } = render(<Status s={s} />);
      expect(container.textContent).toBe(label);
      shapes.add(glyph(container)!.innerHTML);
      unmount();
    }
    expect(shapes.size).toBe(4);
  });

  it("draws the check only when it sees a submission become confirmed, never on load", () => {
    const loaded = render(<Status s="submitted" />);
    expect(loaded.container.querySelector(".status-check")).toBeNull();
    loaded.unmount();

    const { container, rerender } = render(<Status s="applying" />);
    rerender(<Status s="submit_uncertain" />);
    expect(container.querySelector(".status-check")).toBeNull();
    rerender(<Status s="submitted" />);
    expect(container.querySelector(".status-check")).not.toBeNull();
  });
});
