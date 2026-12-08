import { Repo, Dup, Mode } from "./lib.js";  //=> import ./lib.js:Repo | internal lib.ts::Repo exact ;; import ./lib.js:Dup | internal lib.ts::Dup exact ;; import ./lib.js:Mode | internal lib.ts::Mode exact
import type { Thing } from "./lib.js";  //=> import ./lib.js:Thing | internal lib.ts::Thing exact

function a() {
  Dup();  //=> Dup | internal lib.ts::Dup exact | tags=value_and_type
}
function shadowed(Repo: any) {
  Repo.save();  //=> Repo.save | unresolvable untyped_receiver
}
function local(thing: Thing) {
  const Thing = { run() {} };
  thing.run();  //=> thing.run | internal lib.ts::Thing.run inferred | tags=declared_type,interface_dispatch
  Thing.run();  //=> Thing.run | internal main.ts::Thing.run inferred | tags=object_literal
}
function enums() {
  Mode.A.toString();  //=> Mode.A.toString | unresolvable untyped_receiver
}
class Widget {
  handler = () => { this.done(); };  //=> this.done | internal main.ts::Widget.done inferred | tags=this_call
  done() {}
  get repo(): Repo { return new Repo(); }  //=> Repo | internal lib.ts::Repo exact | tags=constructor
  go() {
    this.handler();  //=> this.handler | internal main.ts::Widget.handler inferred | tags=this_call
    this.repo.save();  //=> this.repo.save | internal lib.ts::Repo.save inferred | tags=getter_type
  }
}
function errors() {
  try { a(); } catch (e: unknown) { e.toString(); }  //=> a | internal main.ts::a exact ;; e.toString | unresolvable untyped_receiver
}
function generics<T extends Repo>(x: T, y: Array<Repo>, z: Promise<Repo>) {
  x.save();  //=> x.save | internal lib.ts::Repo.save inferred | tags=generic_bound
  y.push(new Repo());  //=> y.push | external builtin Array.prototype.push | tags=external_receiver_type ;; Repo | internal lib.ts::Repo exact | tags=constructor
  z.then(() => 1);  //=> z.then | external builtin Promise.prototype.then | tags=external_receiver_type
}
