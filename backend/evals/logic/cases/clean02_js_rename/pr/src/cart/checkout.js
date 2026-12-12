import { cartTotal } from "./total.js";

export function summary(items) {
  return { count: items.length, total: cartTotal(items) };
}
