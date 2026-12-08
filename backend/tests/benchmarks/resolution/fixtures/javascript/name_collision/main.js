import { Reader, load as loadA, save } from "./a.js";  //=> import ./a.js:Reader | internal a.js::Reader exact ;; import ./a.js:load | internal a.js::load exact ;; import ./a.js:save | internal a.js::save exact
import { Writer, load as loadB } from "./b.js";  //=> import ./b.js:Writer | internal b.js::Writer exact ;; import ./b.js:load | internal b.js::load exact
function go(thing) {
  loadA();  //=> loadA | internal a.js::load exact
  loadB();  //=> loadB | internal b.js::load exact
  save();  //=> save | internal a.js::save exact
  const r = new Reader();  //=> Reader | internal a.js::Reader exact | tags=constructor
  const w = new Writer();  //=> Writer | internal b.js::Writer exact | tags=constructor
  r.open();  //=> r.open | internal a.js::Reader.open inferred | tags=local_instance
  w.open();  //=> w.open | internal b.js::Writer.open inferred | tags=local_instance
  thing.open();  //=> thing.open | unresolvable untyped_receiver
  thing.close();  //=> thing.close | unresolvable untyped_receiver
  w.close();  //=> w.close | internal b.js::Writer.close inferred | tags=local_instance
}
