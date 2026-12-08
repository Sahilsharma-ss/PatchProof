export function add(a, b) { return a + b; }
export const mul = (a, b) => a * b;
export default function square(x) { return mul(x, x); }  //=> mul | internal lib/math.js::mul exact
export class Counter {
  constructor() { this.n = 0; }
  inc() { this.n = add(this.n, 1); return this; }  //=> add | internal lib/math.js::add exact
}
const hidden = () => 1;
export { hidden as visible };
