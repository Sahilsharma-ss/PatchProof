const base = require("./util.js");  //=> import ./util.js | internal util.ts exact
module.exports = { ...base, extra() { return 1; } };
