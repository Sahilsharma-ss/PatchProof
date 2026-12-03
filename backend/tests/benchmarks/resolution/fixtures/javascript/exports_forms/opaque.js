const base = require("./util.js");  //=> import ./util.js | internal util.js exact
module.exports = { ...base, extra() { return 1; } };
