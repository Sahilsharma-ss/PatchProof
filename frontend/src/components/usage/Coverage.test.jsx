import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { Coverage } from "./RunReport";

const cov = (o) => ({ available: true, not_looked_up: 0, symbols_reviewed: [], symbols_not_reviewed: [], ...o });

describe("Coverage sentence", () => {
  it("uses the singular for one entry not looked at", () => {
    render(<Coverage coverage={cov({ symbols_total: 7, reviewed: 6, not_reviewed: 1 })} />);
    expect(screen.getByText("6 of 7 changed symbols had their source in front of the agent; 1 was not looked at."))
      .toBeInTheDocument();
  });

  it("uses the singular for a single changed symbol and says nothing when all were seen", () => {
    render(<Coverage coverage={cov({ symbols_total: 1, reviewed: 1, not_reviewed: 0 })} />);
    expect(screen.getByText("1 of 1 changed symbol had its source in front of the agent.")).toBeInTheDocument();
  });
});
