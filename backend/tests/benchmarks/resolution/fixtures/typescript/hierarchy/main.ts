import { Shape } from "./shapes.js";  //=> import ./shapes.js:Shape | internal shapes.ts::Shape exact
import * as shapes from "./shapes.js";  //=> import ./shapes.js:* | internal shapes.ts exact
import Base from "./shapes.js";  //=> import ./shapes.js:default | internal shapes.ts::Base exact
import { Shape as ViaBarrel } from "./barrel.js";  //=> import ./barrel.js:Shape | internal shapes.ts::Shape exact
import EventEmitter from "events";  //=> import events:default | external stdlib events
const Old = require("./legacy.js");  //=> import ./legacy.js | internal legacy.ts::Old exact

class Circle extends Shape {  //=> base Shape | internal shapes.ts::Shape exact
  area() { return super.area(); }  //=> super.area | internal shapes.ts::Shape.area exact | tags=super_method
}
class Square extends shapes.Shape {}  //=> base shapes.Shape | internal shapes.ts::Shape exact
class Third extends Base {}  //=> base Base | internal shapes.ts::Base exact
class Fourth extends ViaBarrel {}  //=> base ViaBarrel | internal shapes.ts::Shape exact
class Bus extends EventEmitter {  //=> base EventEmitter | external stdlib events
  go() { return this.emit("x"); }  //=> this.emit | unresolvable external_base
}
class Ancient extends Old {  //=> base Old | internal legacy.ts::Old exact
  go() { return this.ping(); }  //=> this.ping | internal legacy.ts::Old.ping inferred | tags=this_call
}
class Param extends shapes.Nope {}  //=> base shapes.Nope | unresolvable member_not_found
class Anon extends class {} {}  //=> base class {} | unresolvable unsupported_construct
function factory() {
  class Inner extends Circle {}  //=> base Circle | internal main.ts::Circle exact
  return new Inner().area();  //=> new Inner().area | internal main.ts::Circle.area exact | tags=constructor_receiver ;; Inner | internal main.ts::factory.Inner exact | tags=constructor
}
const Expr = class extends Shape {};  //=> base Shape | internal shapes.ts::Shape exact
