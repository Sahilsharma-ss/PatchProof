import { describe, expect, it } from "vitest";

import { ApiError } from "../services/api";
import { describeError } from "./errors";

const err = (status, data, message = "m") => new ApiError(status, message, data);

describe("describeError", () => {
  it("maps every documented retrieval failure", () => {
    expect(describeError(err(0)).kind).toBe("offline");
    expect(describeError(err(401)).kind).toBe("auth");
    expect(describeError(err(404)).kind).toBe("not_found");
    expect(describeError(err(409, { code: "SNAPSHOT_NOT_READY", state: "BUILDING" })).message).toContain("BUILDING");
    expect(describeError(err(413)).kind).toBe("too_large");
    expect(describeError(err(415)).kind).toBe("not_text");
    expect(describeError(err(422, null, "bad range")).message).toBe("bad range");
    expect(describeError(err(500, null, "boom")).kind).toBe("error");
  });
  it("explains each source-unavailable reason and never offers working-tree files", () => {
    for (const reason of ["CLONE_MISSING", "OBJECT_MISSING", "SHALLOW_CLONE", "PATH_NOT_IN_COMMIT", "LINES_OUT_OF_RANGE", "NO_LINE_RANGE"]) {
      const d = describeError(err(409, { code: "SOURCE_UNAVAILABLE", reason }));
      expect(d.kind).toBe("source_unavailable");
      expect(d.reason).toBe(reason);
      expect(d.message).toContain("does not show working-tree files");
    }
  });
});
