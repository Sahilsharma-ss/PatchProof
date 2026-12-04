import square, { add, mul as times, Counter, visible } from "./lib/math.js";  //=> import ./lib/math.js:default | internal lib/math.ts::square exact ;; import ./lib/math.js:add | internal lib/math.ts::add exact ;; import ./lib/math.js:mul | internal lib/math.ts::mul exact ;; import ./lib/math.js:Counter | internal lib/math.ts::Counter exact ;; import ./lib/math.js:visible | internal lib/math.ts::hidden exact
import * as strings from "./lib/strings.js";  //=> import ./lib/strings.js:* | internal lib/strings.ts exact
import { shout } from "./lib/strings";  //=> import ./lib/strings:shout | internal lib/strings.ts::shout exact
import fs from "node:fs";  //=> import node:fs:default | external stdlib fs
import path from "path";  //=> import path:default | external stdlib path
import { readFile } from "fs/promises";  //=> import fs/promises:readFile | external stdlib
import React, { useState } from "react";  //=> import react:default | external third_party react ;; import react:useState | external third_party react.useState
import _ from "lodash/fp";  //=> import lodash/fp:default | external third_party lodash
import "./lib/math.js";  //=> import ./lib/math.js | internal lib/math.ts exact

function run() {
  add(1, 2);  //=> add | internal lib/math.ts::add exact
  times(3, 4);  //=> times | internal lib/math.ts::mul exact
  square(5);  //=> square | internal lib/math.ts::square exact
  visible();  //=> visible | internal lib/math.ts::hidden exact
  shout("x");  //=> shout | internal lib/strings.ts::shout exact
  strings.pad("a", 3);  //=> strings.pad | internal lib/strings.ts::pad exact
  strings.shout("b");  //=> strings.shout | internal lib/strings.ts::shout exact
  strings.missing();  //=> strings.missing | unresolvable member_not_found
  fs.readFileSync("a");  //=> fs.readFileSync | external stdlib fs.readFileSync
  path.join("a", "b");  //=> path.join | external stdlib path.join
  readFile("x");  //=> readFile | external stdlib
  React.createElement("div");  //=> React.createElement | external third_party react.createElement
  useState(0);  //=> useState | external third_party react.useState
  _.map([], (x) => x);  //=> _.map | external third_party lodash.map
  console.log("done");  //=> console.log | external builtin console.log
  Math.max(1, 2);  //=> Math.max | external builtin Math.max
  JSON.parse("{}");  //=> JSON.parse | external builtin JSON.parse
  setTimeout(() => {}, 1);  //=> setTimeout | external builtin setTimeout
  parseInt("3");  //=> parseInt | external builtin parseInt
  const c = new Counter();  //=> Counter | internal lib/math.ts::Counter exact | tags=constructor
  c.inc();  //=> c.inc | internal lib/math.ts::Counter.inc inferred | tags=local_instance
  new Counter().inc();  //=> new Counter().inc | internal lib/math.ts::Counter.inc exact | tags=constructor_receiver ;; Counter | internal lib/math.ts::Counter exact | tags=constructor
  undeclared();  //=> undeclared | unresolvable name_not_found
}
run();  //=> run | internal main.ts::run exact
