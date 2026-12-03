import { f } from "./lib.js";  //=> import ./lib.js:f | internal lib.js::f exact
const k = "go";
const obj = { go() { return 1; } };
function run(name, cb, fns) {
  obj[k]();  //=> obj[k] | unresolvable dynamic_callee
  f()();  //=> f | internal lib.js::f exact ;; f() | unresolvable dynamic_callee
  cb();  //=> cb | unresolvable callable_value
  fns[0]();  //=> fns[0] | unresolvable dynamic_callee
  f.call(null);  //=> f.call | internal lib.js::f inferred | tags=call_apply
  eval("x");  //=> eval | external builtin eval
  new f();  //=> f | internal lib.js::f exact | tags=constructor
  (0, f)();  //=> (0, f) | unresolvable dynamic_callee
  obj.go();  //=> obj.go | internal main.js::obj.go inferred | tags=object_literal
}
