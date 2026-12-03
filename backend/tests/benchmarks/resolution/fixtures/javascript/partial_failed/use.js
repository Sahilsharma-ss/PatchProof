import { fine } from "./ok.js";  //=> import ./ok.js:fine | internal ok.js::fine exact
import { good, after } from "./partial.js";  //=> import ./partial.js:good | internal partial.js::good inferred | tags=partial_target ;; import ./partial.js:after | internal partial.js::after inferred | tags=partial_target
import { lost } from "./dead.js";  //=> import ./dead.js:lost | internal dead.js::lost inferred | tags=partial_target
function run() {
  fine();  //=> fine | internal ok.js::fine exact
  good();  //=> good | internal partial.js::good inferred | tags=partial_target
  after();  //=> after | internal partial.js::after inferred | tags=partial_target
  lost();  //=> lost | internal dead.js::lost inferred | tags=partial_target
  unknown();  //=> unknown | unresolvable name_not_found
  console.log(1);  //=> console.log | external builtin console.log
}
