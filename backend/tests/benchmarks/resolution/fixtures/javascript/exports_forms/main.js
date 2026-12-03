import anon from "./anon.js";  //=> import ./anon.js:default | internal anon.js::default exact
import Thing, { value, answer } from "./klass.js";  //=> import ./klass.js:default | internal klass.js::Thing exact ;; import ./klass.js:value | internal klass.js exact ;; import ./klass.js:answer | internal klass.js exact
import { helper, arrow } from "./viaimport.js";  //=> import ./viaimport.js:helper | internal util.js::helper exact ;; import ./viaimport.js:arrow | internal viaimport.js::arrow exact
import { extra, a } from "./opaque.js";  //=> import ./opaque.js:extra | internal opaque.js::default.extra exact ;; import ./opaque.js:a | unresolvable opaque_exports
const u = require("./util.js");  //=> import ./util.js | internal util.js exact

function go() {
  anon();  //=> anon | internal anon.js::default exact
  new Thing().go();  //=> new Thing().go | internal klass.js::Thing.go exact | tags=constructor_receiver ;; Thing | internal klass.js::Thing exact | tags=constructor
  value();  //=> value | unresolvable callable_value
  answer();  //=> answer | unresolvable callable_value
  helper();  //=> helper | internal util.js::helper exact
  arrow();  //=> arrow | internal viaimport.js::arrow exact
  extra();  //=> extra | internal opaque.js::default.extra exact
  a();  //=> a | unresolvable import_unresolved
  u.b();  //=> u.b | internal util.js::c exact
  u.a();  //=> u.a | internal util.js::a exact
}
