import { Repo, IStore, Store, makeRepo, Util, Shape, Square, over, Box, Mode } from "./lib.js";  //=> import ./lib.js:Repo | internal lib.ts::Repo exact ;; import ./lib.js:IStore | internal lib.ts::IStore exact ;; import ./lib.js:Store | internal lib.ts::Store exact ;; import ./lib.js:makeRepo | internal lib.ts::makeRepo exact ;; import ./lib.js:Util | internal lib.ts::Util exact ;; import ./lib.js:Shape | internal lib.ts::Shape exact ;; import ./lib.js:Square | internal lib.ts::Square exact ;; import ./lib.js:over | internal lib.ts::over exact ;; import ./lib.js:Box | internal lib.ts::Box exact ;; import ./lib.js:Mode | internal lib.ts::Mode exact
import type { Maybe } from "./lib.js";  //=> import ./lib.js:Maybe | internal lib.ts::Maybe exact
import * as lib from "./lib";  //=> import ./lib:* | internal lib.ts exact

class Service {
  private repo: Repo;
  constructor(private store: IStore, protected readonly square: Square, public opt?: Repo) {
    this.repo = makeRepo();  //=> makeRepo | internal lib.ts::makeRepo exact
  }
  run(r: Repo, s: IStore, n: Repo | null, u: Box | Store, a: any, t: string, list: Repo[]): void {
    r.save(1);  //=> r.save | internal lib.ts::Repo.save inferred | tags=declared_type
    s.put("k");  //=> s.put | internal lib.ts::IStore.put inferred | tags=declared_type,interface_dispatch
    n.save(3);  //=> n.save | internal lib.ts::Repo.save inferred | tags=declared_type
    u.put("x");  //=> u.put | ambiguous lib.ts::Box.put, lib.ts::Store.put | tags=union
    a.go();  //=> a.go | unresolvable untyped_receiver
    t.trim();  //=> t.trim | external builtin String.prototype.trim | tags=external_receiver_type
    list.map((x) => x);  //=> list.map | external builtin Array.prototype.map | tags=external_receiver_type
    this.repo.save(5);  //=> this.repo.save | internal lib.ts::Repo.save inferred | tags=declared_type
    this.store.put("x");  //=> this.store.put | internal lib.ts::IStore.put inferred | tags=declared_type,interface_dispatch
    this.square.area();  //=> this.square.area | internal lib.ts::Square.area inferred | tags=declared_type
    this.opt?.save(6);  //=> this.opt?.save | internal lib.ts::Repo.save inferred | tags=declared_type
    makeRepo().save(7);  //=> makeRepo | internal lib.ts::makeRepo exact ;; makeRepo().save | internal lib.ts::Repo.save inferred | tags=return_type
    lib.makeRepo();  //=> lib.makeRepo | internal lib.ts::makeRepo exact
    Repo.create().load();  //=> Repo.create | internal lib.ts::Repo.create exact | tags=static_member ;; Repo.create().load | internal lib.ts::Repo.load inferred | tags=return_type
    Util.twice(2);  //=> Util.twice | internal lib.ts::Util.twice exact
    Util.Deep.leaf();  //=> Util.Deep.leaf | internal lib.ts::Util.Deep.leaf exact
    over("a");  //=> over | internal lib.ts::over exact | tags=overload
    new Box().put("x");  //=> new Box().put | internal lib.ts::Box.put exact | tags=constructor_receiver,overload ;; Box | internal lib.ts::Box exact | tags=constructor
    (r as Repo).save(8);  //=> (r as Repo).save | internal lib.ts::Repo.save inferred | tags=type_assertion
    (a as Store).put("z");  //=> (a as Store).put | internal lib.ts::Store.put inferred | tags=type_assertion
    r!.save(9);  //=> r!.save | internal lib.ts::Repo.save inferred | tags=declared_type
  }
}
function generic<Repo>(x: Repo) {
  x.save();  //=> x.save | unresolvable untyped_receiver | tags=type_parameter
}
class Gen<Store> {
  constructor(private s: Store) {}
  go() { this.s.put("k"); }  //=> this.s.put | unresolvable untyped_receiver | tags=type_parameter
}
function viaAlias(m: Maybe) {
  m.save(1);  //=> m.save | internal lib.ts::Repo.save inferred | tags=type_alias
}
