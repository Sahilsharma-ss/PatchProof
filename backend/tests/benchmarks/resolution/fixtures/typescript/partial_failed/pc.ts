import { fine } from "./ok.js";  //=> import ./ok.js:fine | internal ok.ts::fine inferred | tags=partial_caller
function a() {
  fine();  //=> fine | internal ok.ts::fine inferred | tags=partial_caller
  console.log(1);  //=> console.log | unresolvable partial_file | tags=partial_caller
  missing();  //=> missing | unresolvable partial_file | tags=partial_caller
}
const x = ;
