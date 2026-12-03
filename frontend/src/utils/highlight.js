import hljs from "highlight.js/lib/core";
import java from "highlight.js/lib/languages/java";
import javascript from "highlight.js/lib/languages/javascript";
import python from "highlight.js/lib/languages/python";
import typescript from "highlight.js/lib/languages/typescript";

hljs.registerLanguage("python", python);
hljs.registerLanguage("javascript", javascript);
hljs.registerLanguage("typescript", typescript);
hljs.registerLanguage("java", java);

const LANGUAGES = { python: "python", javascript: "javascript", typescript: "typescript", java: "java", jsx: "javascript", tsx: "typescript" };

const ENTITIES = { "&amp;": "&", "&lt;": "<", "&gt;": ">", "&quot;": '"', "&#x27;": "'", "&#39;": "'" };
const unescapeHtml = (s) => s.replace(/&(amp|lt|gt|quot|#x27|#39);/g, (m) => ENTITIES[m]);

/**
 * The lines of a source slice, split by the SAME rule the backend used to number lines: Python breaks lines at
 * \r\n, \r and \n; every other language at \n only. A trailing terminator does not add an empty line.
 */
export function splitDisplayLines(text, language) {
  if (!text) return [];
  const parts = (language || "").toLowerCase() === "python" ? text.split(/\r\n|\r|\n/) : text.split("\n");
  if (parts[parts.length - 1] === "") parts.pop();
  return (language || "").toLowerCase() === "python" ? parts : parts.map((l) => l.replace(/\r$/, ""));
}

/**
 * Highlighted lines as arrays of { text, cls } segments (never HTML, so repository content cannot inject markup).
 * Highlighting runs over the slice only: a slice that starts inside a block comment or string can be colored
 * wrongly at its start. Unknown languages come back as plain text.
 */
export function highlightLines(text, language) {
  const lines = splitDisplayLines(text, language);
  const lang = LANGUAGES[(language || "").toLowerCase()];
  if (!lang || !lines.length) return lines.map((l) => [{ text: l, cls: "" }]);

  let html;
  try {
    html = hljs.highlight(lines.join("\n"), { language: lang, ignoreIllegals: true }).value;
  } catch {
    return lines.map((l) => [{ text: l, cls: "" }]);
  }

  const out = [[]];
  const stack = [];
  const re = /<span class="([^"]*)">|<\/span>|\n|[^<\n]+/g;
  let m;
  while ((m = re.exec(html)) !== null) {
    const tok = m[0];
    if (m[1] !== undefined) stack.push(m[1]);
    else if (tok === "</span>") stack.pop();
    else if (tok === "\n") out.push([]);
    else out[out.length - 1].push({ text: unescapeHtml(tok), cls: stack.join(" ") });
  }
  return out.map((segs) => (segs.length ? segs : [{ text: "", cls: "" }]));
}
