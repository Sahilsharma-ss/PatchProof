import { calc } from "./total.js";

export function summary(items) {
  return { count: items.length, total: calc(items) };
}
