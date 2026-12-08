import { fa, renamedB, b2, nsc, Dflt, dup } from "./barrel/index.js";  //=> import ./barrel/index.js:fa | internal barrel/a.js::fa exact ;; import ./barrel/index.js:renamedB | internal barrel/b.js::b1 exact ;; import ./barrel/index.js:b2 | internal barrel/b.js::b2 exact ;; import ./barrel/index.js:nsc | internal barrel/c.js exact ;; import ./barrel/index.js:Dflt | internal barrel/d.js::dd exact ;; import ./barrel/index.js:dup | internal barrel/a.js::dup exact
import { dup as d2, onlyE, fa as fa2 } from "./barrel2.js";  //=> import ./barrel2.js:dup | ambiguous barrel/a.js::dup, barrel/e.js::dup ;; import ./barrel2.js:onlyE | internal barrel/e.js::onlyE exact ;; import ./barrel2.js:fa | internal barrel/a.js::fa exact
import dflt from "./barrel/index.js";  //=> import ./barrel/index.js:default | unresolvable member_not_found
import { zzz } from "./barrel/index.js";  //=> import ./barrel/index.js:zzz | unresolvable member_not_found
import { q, fromY } from "./cyc/x.js";  //=> import ./cyc/x.js:q | unresolvable member_not_found ;; import ./cyc/x.js:fromY | internal cyc/y.js::fromY exact

function use() {
  fa();  //=> fa | internal barrel/a.js::fa exact
  renamedB();  //=> renamedB | internal barrel/b.js::b1 exact
  b2();  //=> b2 | internal barrel/b.js::b2 exact
  nsc.fc();  //=> nsc.fc | internal barrel/c.js::fc exact
  Dflt();  //=> Dflt | internal barrel/d.js::dd exact
  dup();  //=> dup | internal barrel/a.js::dup exact
  d2();  //=> d2 | ambiguous barrel/a.js::dup, barrel/e.js::dup
  onlyE();  //=> onlyE | internal barrel/e.js::onlyE exact
  fa2();  //=> fa2 | internal barrel/a.js::fa exact
  zzz();  //=> zzz | unresolvable import_unresolved
  q();  //=> q | unresolvable import_unresolved
  fromY();  //=> fromY | internal cyc/y.js::fromY exact
  dflt();  //=> dflt | unresolvable import_unresolved
}
