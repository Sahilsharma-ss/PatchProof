import { helper, other, third } from "./lib.js";  //=> import ./lib.js:helper | internal lib.js::helper exact ;; import ./lib.js:other | internal lib.js::other exact ;; import ./lib.js:third | internal lib.js::third exact

function shadowParam(helper) {
  helper();  //=> helper | unresolvable callable_value
}
function viaClosure() {
  other();  //=> other | internal lib.js::other exact
  const inner = () => third();  //=> third | internal lib.js::third exact
  inner();  //=> inner | internal main.js::viaClosure.inner exact
}
function nestedDecl() {
  function leaf() { return 1; }
  return leaf();  //=> leaf | internal main.js::nestedDecl.leaf exact
}
function callbackShadow(items) {
  items.forEach((helper) => helper());  //=> items.forEach | unresolvable untyped_receiver ;; helper | unresolvable callable_value | tags=needs_block_scopes
}
function blockShadow(flag) {
  if (flag) { const other = () => 1; other(); }  //=> other | internal main.js::blockShadow.other exact | tags=needs_block_scopes
}
function afterBlock(flag) {
  if (flag) { const third = () => 1; third(); }  //=> third | internal main.js::afterBlock.third exact | tags=needs_block_scopes
  third();  //=> third | internal lib.js::third exact | tags=needs_block_scopes
}
function topLevelLocalHides() {
  function helper() {}
  helper();  //=> helper | internal main.js::topLevelLocalHides.helper exact | tags=needs_block_scopes
}
function destructured({ helper }) {
  helper();  //=> helper | unresolvable callable_value
}
function destructuredLoop(pairs) {
  for (const [k, other] of pairs) { other(); }  //=> other | unresolvable callable_value | tags=needs_block_scopes
}
function usesModuleLevel() {
  return moduleLocal();  //=> moduleLocal | internal main.js::moduleLocal exact
}
function moduleLocal() { return 1; }
moduleLocal();  //=> moduleLocal | internal main.js::moduleLocal exact
other();  //=> other | internal lib.js::other exact
const later = () => {
  helper();  //=> helper | internal lib.js::helper exact
};
later();  //=> later | internal main.js::later exact
