import { render } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { StateBadge } from "@/components/StateBadge";

describe("StateBadge", () => {
  it("renders a human label with the matching tone", () => {
    const { container } = render(<StateBadge state="waiting_approval" />);

    expect(container.textContent).toContain("Waiting Approval");
    expect(container.querySelector(".badge--warn")).not.toBeNull();
  });

  it("renders a muted badge when a step has no action yet", () => {
    const { container } = render(<StateBadge state={null} />);

    expect(container.textContent).toContain("Not started");
    expect(container.querySelector(".badge--muted")).not.toBeNull();
  });
});
