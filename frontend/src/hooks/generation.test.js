import { describe, expect, it } from "vitest";

import { generationOf } from "./generation";

describe("generationOf", () => {
  it("changes with the commit and with re-publication of the same commit", () => {
    const a = generationOf({ commit_sha: "a", ready_at: "t1" });
    expect(generationOf({ commit_sha: "b", ready_at: "t1" })).not.toBe(a);
    expect(generationOf({ commit_sha: "a", ready_at: "t2" })).not.toBe(a);
    expect(generationOf({ commit_sha: "a", ready_at: "t1" })).toBe(a);
  });
  it("is stable for a missing status", () => {
    expect(generationOf(null)).toBe(generationOf(undefined));
  });
});
