import anon from "./anon.js";  //=> import ./anon.js:default | internal anon.ts::default exact
import Thing, { value, answer } from "./klass.js";  //=> import ./klass.js:default | internal klass.ts::Thing exact ;; import ./klass.js:value | internal klass.ts exact ;; import ./klass.js:answer | internal klass.ts exact
import { helper, arrow } from "./viaimport.js";  //=> import ./viaimport.js:helper | internal util.ts::helper exact ;; import ./viaimport.js:arrow | internal viaimport.ts::arrow exact
import { extra, a } from "./opaque.js";  //=> import ./opaque.js:extra | internal opaque.ts::default.extra exact ;; import ./opaque.js:a | unresolvable opaque_exports
const u = require("./util.js");  //=> import ./util.js | internal util.ts exact

function go() {
  anon();  //=> anon | internal anon.ts::default exact
  new Thing().go();  //=> new Thing().go | internal klass.ts::Thing.go exact | tags=constructor_receiver ;; Thing | internal klass.ts::Thing exact | tags=constructor
  value();  //=> value | unresolvable callable_value
  answer();  //=> answer | unresolvable callable_value
  helper();  //=> helper | internal util.ts::helper exact
  arrow();  //=> arrow | internal viaimport.ts::arrow exact
  extra();  //=> extra | internal opaque.ts::default.extra exact
  a();  //=> a | unresolvable import_unresolved
  u.b();  //=> u.b | internal util.ts::c exact
  u.a();  //=> u.a | internal util.ts::a exact
}
