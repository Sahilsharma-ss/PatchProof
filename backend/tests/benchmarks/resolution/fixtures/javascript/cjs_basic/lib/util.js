function helper(x) { return x; }
function other() {}
class Box { open() { return helper(1); } }  //=> helper | internal lib/util.js::helper exact
module.exports = { helper, renamed: other, Box };
