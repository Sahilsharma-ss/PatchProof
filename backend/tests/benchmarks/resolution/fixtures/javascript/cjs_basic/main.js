const util = require("./lib/util");  //=> import ./lib/util | internal lib/util.js exact
const { helper, renamed } = require("./lib/util");  //=> import ./lib/util:helper | internal lib/util.js::helper exact ;; import ./lib/util:renamed | internal lib/util.js::other exact
const make = require("./lib/fn");  //=> import ./lib/fn | internal lib/fn.js::make exact
const Engine = require("./lib/klass");  //=> import ./lib/klass | internal lib/klass.js::Engine exact
const named = require("./lib/named");  //=> import ./lib/named | internal lib/named.js exact
const { alpha } = require("./lib/named");  //=> import ./lib/named:alpha | internal lib/named.js::alpha exact
const beta = require("./lib/named").beta;  //=> import ./lib/named:beta | internal lib/named.js::beta exact
const fs = require("fs");  //=> import fs | external stdlib fs
const express = require("express");  //=> import express | external third_party express
const missing = require("./lib/nothing");  //=> import ./lib/nothing | unresolvable module_not_found

function go() {
  util.helper(1);  //=> util.helper | internal lib/util.js::helper exact
  helper(2);  //=> helper | internal lib/util.js::helper exact
  renamed();  //=> renamed | internal lib/util.js::other exact
  make({});  //=> make | internal lib/fn.js::make exact
  new Engine().start();  //=> new Engine().start | internal lib/klass.js::Engine.start exact | tags=constructor_receiver ;; Engine | internal lib/klass.js::Engine exact | tags=constructor
  Engine.create();  //=> Engine.create | internal lib/klass.js::Engine.create exact
  named.alpha();  //=> named.alpha | internal lib/named.js::alpha exact
  named.beta();  //=> named.beta | internal lib/named.js::beta exact
  named.gamma();  //=> named.gamma | internal lib/named.js::gamma exact
  alpha();  //=> alpha | internal lib/named.js::alpha exact
  beta();  //=> beta | internal lib/named.js::beta exact
  fs.existsSync("x");  //=> fs.existsSync | external stdlib fs.existsSync
  express();  //=> express | external third_party express
  missing();  //=> missing | unresolvable import_unresolved
  util.nope();  //=> util.nope | unresolvable member_not_found
}
go();  //=> go | internal main.js::go exact
