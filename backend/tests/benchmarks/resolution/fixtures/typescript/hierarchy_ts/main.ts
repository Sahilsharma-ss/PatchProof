interface A { a(): void }
interface B extends A { b(): void }  //=> base A | internal main.ts::A exact
class C implements A, B {  //=> base A | internal main.ts::A exact ;; base B | internal main.ts::B exact
  a() {}
  b() { this.a(); }  //=> this.a | internal main.ts::C.a inferred | tags=this_call
}
interface D extends A, Missing { d(): void }  //=> base A | internal main.ts::A exact ;; base Missing | unresolvable name_not_found
abstract class Base { abstract go(): void; helper(): void {} }
class E extends Base implements A {  //=> base Base | internal main.ts::Base exact ;; base A | internal main.ts::A exact
  go() { this.helper(); }  //=> this.helper | internal main.ts::Base.helper inferred | tags=this_call
  a() {}
}
function useB(b: B, d: D) {
  b.b();  //=> b.b | internal main.ts::B.b inferred | tags=declared_type,interface_dispatch
  b.a();  //=> b.a | internal main.ts::A.a inferred | tags=declared_type,interface_dispatch
  d.d();  //=> d.d | internal main.ts::D.d inferred | tags=declared_type,interface_dispatch
  d.a();  //=> d.a | unresolvable mro_incomplete | tags=declared_type
}
