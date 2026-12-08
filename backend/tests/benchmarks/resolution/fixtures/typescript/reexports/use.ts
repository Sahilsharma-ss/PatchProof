import { fa, renamedB, b2, nsc, Dflt, dup } from "./barrel/index.js";  //=> import ./barrel/index.js:fa | internal barrel/a.ts::fa exact ;; import ./barrel/index.js:renamedB | internal barrel/b.ts::b1 exact ;; import ./barrel/index.js:b2 | internal barrel/b.ts::b2 exact ;; import ./barrel/index.js:nsc | internal barrel/c.ts exact ;; import ./barrel/index.js:Dflt | internal barrel/d.ts::dd exact ;; import ./barrel/index.js:dup | internal barrel/a.ts::dup exact
import { dup as d2, onlyE, fa as fa2 } from "./barrel2.js";  //=> import ./barrel2.js:dup | ambiguous barrel/a.ts::dup, barrel/e.ts::dup ;; import ./barrel2.js:onlyE | internal barrel/e.ts::onlyE exact ;; import ./barrel2.js:fa | internal barrel/a.ts::fa exact
import dflt from "./barrel/index.js";  //=> import ./barrel/index.js:default | unresolvable member_not_found
import { zzz } from "./barrel/index.js";  //=> import ./barrel/index.js:zzz | unresolvable member_not_found
import { q, fromY } from "./cyc/x.js";  //=> import ./cyc/x.js:q | unresolvable member_not_found ;; import ./cyc/x.js:fromY | internal cyc/y.ts::fromY exact

function use() {
  fa();  //=> fa | internal barrel/a.ts::fa exact
  renamedB();  //=> renamedB | internal barrel/b.ts::b1 exact
  b2();  //=> b2 | internal barrel/b.ts::b2 exact
  nsc.fc();  //=> nsc.fc | internal barrel/c.ts::fc exact
  Dflt();  //=> Dflt | internal barrel/d.ts::dd exact
  dup();  //=> dup | internal barrel/a.ts::dup exact
  d2();  //=> d2 | ambiguous barrel/a.ts::dup, barrel/e.ts::dup
  onlyE();  //=> onlyE | internal barrel/e.ts::onlyE exact
  fa2();  //=> fa2 | internal barrel/a.ts::fa exact
  zzz();  //=> zzz | unresolvable import_unresolved
  q();  //=> q | unresolvable import_unresolved
  fromY();  //=> fromY | internal cyc/y.ts::fromY exact
  dflt();  //=> dflt | unresolvable import_unresolved
}
