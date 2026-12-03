const fs = require("fs");
const { join, resolve: res } = require("path");
const chunk = require("lodash").chunk;
function read(p) { return fs.readFileSync(join(p, "x")); }
const write = function (p, d) { return fs.writeFileSync(p, d); };
class Store { constructor() { this.items = []; } add(i) { this.items.push(i); } }
module.exports = { read, write, Store, VERSION: "1" };
exports.helper = function () {};
