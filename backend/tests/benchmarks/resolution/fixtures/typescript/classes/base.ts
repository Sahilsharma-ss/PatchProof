export class Animal {
  constructor(name) { this.name = name; }
  speak() { return this.describe(); }  //=> this.describe | internal base.ts::Animal.describe inferred | tags=this_call
  describe() { return "a"; }
  static make() { return new Animal("m"); }  //=> Animal | internal base.ts::Animal exact | tags=constructor
  static build() { return 1; }
}
export class Dog extends Animal {  //=> base Animal | internal base.ts::Animal exact
  constructor(name) { super(name); }  //=> super | internal base.ts::Animal exact | tags=super_constructor
  speak() { super.speak(); return this.describe(); }  //=> super.speak | internal base.ts::Animal.speak exact | tags=super_method ;; this.describe | internal base.ts::Dog.describe inferred | tags=this_call
  describe() { return "dog"; }
  fetch() { return this.tail(); }  //=> this.tail | unresolvable member_not_found
}
