import { u } from "../utils";  //=> import ../utils:u | internal src/utils/index.js::u exact
import { s } from "../utils/str.js";  //=> import ../utils/str.js:s | internal src/utils/str.js::s exact
import { u2 } from "../../src/utils";  //=> import ../../src/utils:u2 | internal src/utils/index.js::u2 exact
export function main() {
  u();  //=> u | internal src/utils/index.js::u exact
  s();  //=> s | internal src/utils/str.js::s exact
  u2();  //=> u2 | internal src/utils/index.js::u2 exact
}
