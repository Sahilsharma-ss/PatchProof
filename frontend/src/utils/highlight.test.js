import { describe, expect, it } from "vitest";

import { highlightLines, splitDisplayLines } from "./highlight";

describe("splitDisplayLines follows the backend line rule", () => {
  it("python breaks at CRLF, CR and LF", () => {
    expect(splitDisplayLines("a\r\nb\rc\nd", "python")).toEqual(["a", "b", "c", "d"]);
  });
  it("other languages break at LF only and drop the CR of CRLF", () => {
    expect(splitDisplayLines("a\r\nb\rc\nd", "javascript")).toEqual(["a", "b\rc", "d"]);
  });
  it("a trailing terminator adds no empty line; empty text has no lines", () => {
    expect(splitDisplayLines("a\nb\n", "java")).toEqual(["a", "b"]);
    expect(splitDisplayLines("", "python")).toEqual([]);
  });
});

describe("highlightLines", () => {
  it("returns one segment list per line and keeps the text exactly", () => {
    const out = highlightLines("def f(a):\n    return a < 2\n", "python");
    expect(out).toHaveLength(2);
    expect(out.map((l) => l.map((s) => s.text).join(""))).toEqual(["def f(a):", "    return a < 2"]);
    expect(out[0].some((s) => s.cls.includes("hljs-keyword"))).toBe(true);
  });
  it("closes and reopens multi-line constructs so every line is self-contained", () => {
    const out = highlightLines('x = """a\nb"""\n', "python");
    expect(out).toHaveLength(2);
    expect(out[1].some((s) => s.cls.includes("hljs-string"))).toBe(true);
  });
  it("never produces markup: repository text is returned as plain text segments", () => {
    const evil = '<img src=x onerror=alert(1)> & "q"';
    const out = highlightLines(`s = '${evil}'`, "python");
    expect(out[0].map((s) => s.text).join("")).toBe(`s = '${evil}'`);
  });
  it("unknown languages are plain text", () => {
    expect(highlightLines("a\nb", "cobol")).toEqual([[{ text: "a", cls: "" }], [{ text: "b", cls: "" }]]);
  });
});
