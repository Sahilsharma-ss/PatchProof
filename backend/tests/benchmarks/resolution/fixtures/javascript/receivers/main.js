import { Repo, Logger, makeCfg } from "./lib.js";  //=> import ./lib.js:Repo | internal lib.js::Repo exact ;; import ./lib.js:Logger | internal lib.js::Logger exact ;; import ./lib.js:makeCfg | internal lib.js::makeCfg exact

class Service {
  constructor() {
    this.repo = new Repo();  //=> Repo | internal lib.js::Repo exact | tags=constructor
    this.log = new Logger();  //=> Logger | internal lib.js::Logger exact | tags=constructor
    this.cfg = makeCfg();  //=> makeCfg | internal lib.js::makeCfg exact
  }
  run() {
    this.repo.save();  //=> this.repo.save | internal lib.js::Repo.save inferred | tags=attribute_type
    this.log.info();  //=> this.log.info | internal lib.js::Logger.info inferred | tags=attribute_type
    this.cfg.get();  //=> this.cfg.get | unresolvable untyped_receiver
    this.other.go();  //=> this.other.go | unresolvable member_not_found
    this.repo.nothing();  //=> this.repo.nothing | unresolvable member_not_found
  }
}
class Twice {
  constructor() { this.a = new Repo(); this.a = new Logger(); }  //=> Repo | internal lib.js::Repo exact | tags=constructor ;; Logger | internal lib.js::Logger exact | tags=constructor
  use() { this.a.save(); }  //=> this.a.save | unresolvable untyped_receiver
}
function fromParam(p) { p.go(); }  //=> p.go | unresolvable untyped_receiver
function locals() {
  const r = new Repo();  //=> Repo | internal lib.js::Repo exact | tags=constructor
  r.save();  //=> r.save | internal lib.js::Repo.save inferred | tags=local_instance
  r.load();  //=> r.load | internal lib.js::Repo.load inferred | tags=local_instance
  let m = new Repo();  //=> Repo | internal lib.js::Repo exact | tags=constructor
  m.save();  //=> m.save | internal lib.js::Repo.save inferred | tags=let_binding,mutable_binding
  const alias = r;
  alias.save();  //=> alias.save | internal lib.js::Repo.save inferred | tags=local_instance
  const fn = makeCfg;
  fn();  //=> fn | internal lib.js::makeCfg exact
  const w = new Map();  //=> Map | external builtin Map | tags=constructor
  w.get(1);  //=> w.get | external builtin Map.prototype.get | tags=external_receiver_type
  const s = "a";
  s.toUpperCase();  //=> s.toUpperCase | external builtin String.prototype.toUpperCase | tags=external_receiver_type
  makeCfg().x();  //=> makeCfg | internal lib.js::makeCfg exact ;; makeCfg().x | unresolvable untyped_receiver
  const derived = new Repo().load;  //=> Repo | internal lib.js::Repo exact | tags=constructor
  derived.save();  //=> derived.save | unresolvable untyped_receiver
  r?.save();  //=> r?.save | internal lib.js::Repo.save inferred | tags=local_instance
}
