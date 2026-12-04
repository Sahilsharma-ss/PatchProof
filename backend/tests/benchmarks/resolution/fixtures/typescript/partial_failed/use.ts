import { fine } from "./ok.js";  //=> import ./ok.js:fine | internal ok.ts::fine exact
import { good, after } from "./partial.js";  //=> import ./partial.js:good | internal partial.ts::good inferred | tags=partial_target ;; import ./partial.js:after | internal partial.ts::after inferred | tags=partial_target
import { lost } from "./dead.js";  //=> import ./dead.js:lost | internal dead.ts::lost inferred | tags=partial_target
function run() {
  fine();  //=> fine | internal ok.ts::fine exact
  good();  //=> good | internal partial.ts::good inferred | tags=partial_target
  after();  //=> after | internal partial.ts::after inferred | tags=partial_target
  lost();  //=> lost | internal dead.ts::lost inferred | tags=partial_target
  unknown();  //=> unknown | unresolvable name_not_found
  console.log(1);  //=> console.log | external builtin console.log
}
