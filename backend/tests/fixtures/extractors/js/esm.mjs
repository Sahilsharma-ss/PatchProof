/** Billing helpers. */
"use strict";
import defaultLogger, { warn, error as logError } from "./logger.js";
import * as utils from "../utils/index.js";
import "./side-effect.js";
import { a as aa, b } from "pkg-name";

export const TAX = 0.18;
export let counter = 0;
export function add(a, b = 2, ...rest) { return a + b; }
export async function fetchUser({ id, active = false }, [first, second]) {
  const res = await fetch(`/u/${id}`);
  return res?.json();
}
export default class Account extends Base {
  static #count = 0;
  #secret = 1;
  balance = 0;
  static create(name) { return new Account(name); }
  constructor(owner) { super(owner); this.owner = owner; Account.#count++; }
  get total() { return this.balance; }
  set total(v) { this.balance = v; }
  async *stream() { yield 1; }
  [Symbol.iterator]() { return this; }
  deposit(x) {
    if (x > 0) { this.balance += x; } else { throw new Error("bad"); }
    return this.#audit(x);
  }
  #audit(x) { logError(x); return x; }
  static { Account.#count = 1; }
}
export { add as plus, TAX as RATE };
export * from "./more.js";
export * as ns from "./ns.js";
export { default as Other } from "./other.js";

const handlers = { onOk(x) { return x; }, onFail: function (e) { return e; }, onTick: (t) => t * 2 };
const compose = (...fns) => (x) => fns.reduceRight((v, f) => f(v), x);
function outer() {
  const inner = () => helper();
  function helper() { return 1; }
  return inner();
}
(function iife() { console.log("hi"); })();
[1, 2, 3].map((n) => n * 2).filter(Boolean).forEach(function (v) { warn(v); });
const lazy = await import("./lazy.js");
const cfg = process.env.X ?? "d";
tag`hello ${cfg}`;
defaultLogger?.method?.();
