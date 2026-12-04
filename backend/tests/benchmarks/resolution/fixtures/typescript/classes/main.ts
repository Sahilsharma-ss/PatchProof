import { Animal, Dog } from "./base.js";  //=> import ./base.js:Animal | internal base.ts::Animal exact ;; import ./base.js:Dog | internal base.ts::Dog exact
import React from "react";  //=> import react:default | external third_party react

class Widget extends React.Component {  //=> base React.Component | external third_party react.Component
  render() { return this.setState({}); }  //=> this.setState | unresolvable external_base
}
class Mixed extends mixin(Animal) {}  //=> base mixin(Animal) | unresolvable unsupported_construct ;; mixin | unresolvable name_not_found
class Orphan extends Missing {}  //=> base Missing | unresolvable name_not_found
class A1 extends B1 {  //=> base B1 | internal main.ts::B1 exact
  run() { return this.nothing(); }  //=> this.nothing | unresolvable cycle
}
class B1 extends A1 {}  //=> base A1 | internal main.ts::A1 exact
class Handler {
  constructor() { this.handler = () => 1; }
  handler() { return 2; }
  go() { return this.handler(); }  //=> this.handler | unresolvable rebound
}
class Local extends Dog {  //=> base Dog | internal base.ts::Dog exact
  go() { this.fetch(); this.speak(); return this.describe(); }  //=> this.fetch | internal base.ts::Dog.fetch inferred | tags=this_call ;; this.speak | internal base.ts::Dog.speak inferred | tags=this_call ;; this.describe | internal base.ts::Dog.describe inferred | tags=this_call
}
class Rebind {
  go() { return 1; }
  arrow() { [1].forEach(() => this.go()); }  //=> [1].forEach | external builtin Array.prototype.forEach | tags=external_receiver_type ;; this.go | internal main.ts::Rebind.go inferred | tags=this_call
  plain() {
    [1].forEach(function () {  //=> [1].forEach | external builtin Array.prototype.forEach | tags=external_receiver_type
      this.go();  //=> this.go | unresolvable untyped_receiver | tags=this_rebound
    });
  }
}

function demo() {
  new Dog("a").speak();  //=> new Dog("a").speak | internal base.ts::Dog.speak exact | tags=constructor_receiver ;; Dog | internal base.ts::Dog exact | tags=constructor
  const d = new Dog("x");  //=> Dog | internal base.ts::Dog exact | tags=constructor
  d.fetch();  //=> d.fetch | internal base.ts::Dog.fetch inferred | tags=local_instance
  d.bark();  //=> d.bark | unresolvable member_not_found
  Dog.build();  //=> Dog.build | internal base.ts::Animal.build exact | tags=static_inherited
  Animal.make();  //=> Animal.make | internal base.ts::Animal.make exact
  Animal.nothing();  //=> Animal.nothing | unresolvable member_not_found
  Animal.speak();  //=> Animal.speak | unresolvable member_not_found | tags=instance_method_on_class
  new Widget().render();  //=> new Widget().render | internal main.ts::Widget.render exact | tags=constructor_receiver ;; Widget | internal main.ts::Widget exact | tags=constructor
}
