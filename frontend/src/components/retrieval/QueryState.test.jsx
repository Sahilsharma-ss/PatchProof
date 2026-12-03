import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { ApiError } from "../../services/api";
import { QueryState } from "./QueryState";

const q = (o) => ({ isPending: false, isError: false, data: undefined, refetch: vi.fn(), ...o });

describe("QueryState", () => {
  it("shows a busy loading state", () => {
    render(<QueryState query={q({ isPending: true })}>{() => <p>data</p>}</QueryState>);
    expect(screen.getByLabelText("Loading")).toHaveAttribute("aria-busy", "true");
  });
  it("shows an empty state instead of rendering children", () => {
    render(<QueryState query={q({ data: [] })} isEmpty={(d) => d.length === 0} empty={{ title: "Nothing" }}>{() => <p>data</p>}</QueryState>);
    expect(screen.getByText("Nothing")).toBeInTheDocument();
    expect(screen.queryByText("data")).not.toBeInTheDocument();
  });
  it("describes a documented error and offers retry, except when signed out", () => {
    const err = new ApiError(409, "x", { code: "SNAPSHOT_NOT_READY", state: "BUILDING" });
    const { rerender } = render(<QueryState query={q({ isError: true, error: err })}>{() => null}</QueryState>);
    expect(screen.getByRole("alert")).toHaveTextContent("BUILDING");
    expect(screen.getByRole("button", { name: /Try again/ })).toBeInTheDocument();
    rerender(<QueryState query={q({ isError: true, error: new ApiError(401, "x") })}>{() => null}</QueryState>);
    expect(screen.queryByRole("button", { name: /Try again/ })).not.toBeInTheDocument();
  });
  it("renders data", () => {
    render(<QueryState query={q({ data: [1] })}>{(d) => <p>{d.length} item</p>}</QueryState>);
    expect(screen.getByText("1 item")).toBeInTheDocument();
  });
});
