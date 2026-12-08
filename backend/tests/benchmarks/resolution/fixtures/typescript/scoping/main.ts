import { helper, other, third } from "./lib.js";  //=> import ./lib.js:helper | internal lib.ts::helper exact ;; import ./lib.js:other | internal lib.ts::other exact ;; import ./lib.js:third | internal lib.ts::third exact

function shadowParam(helper) {
  helper();  //=> helper | unresolvable callable_value
}
function viaClosure() {
  other();  //=> other | internal lib.ts::other exact
  const inner = () => third();  //=> third | internal lib.ts::third exact
  inner();  //=> inner | internal main.ts::viaClosure.inner exact
}
function nestedDecl() {
  function leaf() { return 1; }
  return leaf();  //=> leaf | internal main.ts::nestedDecl.leaf exact
}
function callbackShadow(items) {
  items.forEach((helper) => helper());  //=> items.forEach | unresolvable untyped_receiver ;; helper | unresolvable callable_value | tags=needs_block_scopes
}
function blockShadow(flag) {
  if (flag) { const other = () => 1; other(); }  //=> other | internal main.ts::blockShadow.other exact | tags=needs_block_scopes
}
function afterBlock(flag) {
  if (flag) { const third = () => 1; third(); }  //=> third | internal main.ts::afterBlock.third exact | tags=needs_block_scopes
  third();  //=> third | internal lib.ts::third exact | tags=needs_block_scopes
}
function topLevelLocalHides() {
  function helper() {}
  helper();  //=> helper | internal main.ts::topLevelLocalHides.helper exact | tags=needs_block_scopes
}
function destructured({ helper }) {
  helper();  //=> helper | unresolvable callable_value
}
function destructuredLoop(pairs) {
  for (const [k, other] of pairs) { other(); }  //=> other | unresolvable callable_value | tags=needs_block_scopes
}
function usesModuleLevel() {
  return moduleLocal();  //=> moduleLocal | internal main.ts::moduleLocal exact
}
function moduleLocal() { return 1; }
moduleLocal();  //=> moduleLocal | internal main.ts::moduleLocal exact
other();  //=> other | internal lib.ts::other exact
const later = () => {
  helper();  //=> helper | internal lib.ts::helper exact
};
later();  //=> later | internal main.ts::later exact
