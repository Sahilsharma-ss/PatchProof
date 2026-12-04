import { Reader, load as loadA, save } from "./a.js";  //=> import ./a.js:Reader | internal a.ts::Reader exact ;; import ./a.js:load | internal a.ts::load exact ;; import ./a.js:save | internal a.ts::save exact
import { Writer, load as loadB } from "./b.js";  //=> import ./b.js:Writer | internal b.ts::Writer exact ;; import ./b.js:load | internal b.ts::load exact
function go(thing) {
  loadA();  //=> loadA | internal a.ts::load exact
  loadB();  //=> loadB | internal b.ts::load exact
  save();  //=> save | internal a.ts::save exact
  const r = new Reader();  //=> Reader | internal a.ts::Reader exact | tags=constructor
  const w = new Writer();  //=> Writer | internal b.ts::Writer exact | tags=constructor
  r.open();  //=> r.open | internal a.ts::Reader.open inferred | tags=local_instance
  w.open();  //=> w.open | internal b.ts::Writer.open inferred | tags=local_instance
  thing.open();  //=> thing.open | unresolvable untyped_receiver
  thing.close();  //=> thing.close | unresolvable untyped_receiver
  w.close();  //=> w.close | internal b.ts::Writer.close inferred | tags=local_instance
}
