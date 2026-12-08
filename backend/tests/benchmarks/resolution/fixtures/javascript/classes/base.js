export class Animal {
  constructor(name) { this.name = name; }
  speak() { return this.describe(); }  //=> this.describe | internal base.js::Animal.describe inferred | tags=this_call
  describe() { return "a"; }
  static make() { return new Animal("m"); }  //=> Animal | internal base.js::Animal exact | tags=constructor
  static build() { return 1; }
}
export class Dog extends Animal {  //=> base Animal | internal base.js::Animal exact
  constructor(name) { super(name); }  //=> super | internal base.js::Animal exact | tags=super_constructor
  speak() { super.speak(); return this.describe(); }  //=> super.speak | internal base.js::Animal.speak exact | tags=super_method ;; this.describe | internal base.js::Dog.describe inferred | tags=this_call
  describe() { return "dog"; }
  fetch() { return this.tail(); }  //=> this.tail | unresolvable member_not_found
}
