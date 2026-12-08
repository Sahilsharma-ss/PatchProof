package q;

interface Shape {
    double area();
    default String describe() { return "shape"; }
    static Shape unit() { return null; }
    int K = 1;
}
abstract class Poly implements Shape {  //=> base Shape | internal q/Shapes.java::Shape exact
    protected int sides;
    abstract int count();
    public double area() { return count(); }  //=> count | internal q/Shapes.java::Poly.count exact | tags=implicit_this
    void show() {
        count();  //=> count | internal q/Shapes.java::Poly.count exact | tags=implicit_this
        this.area();  //=> this.area | internal q/Shapes.java::Poly.area exact | tags=this_call
        describe();  //=> describe | internal q/Shapes.java::Shape.describe exact | tags=interface_default
        Shape.unit();  //=> Shape.unit | internal q/Shapes.java::Shape.unit exact | tags=static_call
    }
}
class Sq extends Poly {  //=> base Poly | internal q/Shapes.java::Poly exact
    int count() { return 4; }
    void t(Shape s, Poly p, Sq q) {
        super.area();  //=> super.area | internal q/Shapes.java::Poly.area exact | tags=super_call
        count();  //=> count | internal q/Shapes.java::Sq.count exact | tags=implicit_this
        s.area();  //=> s.area | internal q/Shapes.java::Shape.area exact | tags=interface_dispatch
        p.count();  //=> p.count | internal q/Shapes.java::Poly.count exact
        q.show();  //=> q.show | internal q/Shapes.java::Poly.show exact | tags=inherited
        q.describe();  //=> q.describe | internal q/Shapes.java::Shape.describe exact | tags=interface_default
        s.nothing();  //=> s.nothing | unresolvable member_not_found
        p.hashCode();  //=> p.hashCode | external stdlib java.lang.Object.hashCode | tags=object_method
    }
}
enum Color {
    RED, GREEN;  //=> Color | internal q/Shapes.java::Color exact | tags=enum_constant ;; Color | internal q/Shapes.java::Color exact | tags=enum_constant
    Color next() { return values()[0]; }  //=> values | external stdlib java.lang.Enum.values | tags=enum_implicit
    void t() { name(); ordinal(); Color.valueOf("RED"); next(); }  //=> name | external stdlib java.lang.Enum.name | tags=enum_implicit ;; ordinal | external stdlib java.lang.Enum.ordinal | tags=enum_implicit ;; Color.valueOf | external stdlib java.lang.Enum.valueOf | tags=enum_implicit ;; next | internal q/Shapes.java::Color.next exact | tags=implicit_this
}
record Pt(int x, int y) {
    int sum() { return x() + y(); }  //=> x | internal q/Shapes.java::Pt inferred | tags=record_accessor ;; y | internal q/Shapes.java::Pt inferred | tags=record_accessor
    int twice() { return sum() * 2; }  //=> sum | internal q/Shapes.java::Pt.sum exact | tags=implicit_this
}
class Outer {
    static class Nest { static void make() {} void inst() {} }
    class In { void go() { helper(); } }  //=> helper | internal q/Shapes.java::Outer.helper exact | tags=outer_instance
    void helper() {}
    void t() {
        Nest.make();  //=> Nest.make | internal q/Shapes.java::Outer.Nest.make exact | tags=static_call
        new Nest().inst();  //=> new Nest().inst | internal q/Shapes.java::Outer.Nest.inst exact | tags=constructor_receiver ;; Nest | internal q/Shapes.java::Outer.Nest exact | tags=constructor
        Outer.Nest.make();  //=> Outer.Nest.make | internal q/Shapes.java::Outer.Nest.make exact | tags=static_call
        new In().go();  //=> new In().go | internal q/Shapes.java::Outer.In.go exact | tags=constructor_receiver ;; In | internal q/Shapes.java::Outer.In exact | tags=constructor
    }
}
class Boom extends Exception {  //=> base Exception | external stdlib java.lang.Exception
    void t() { getMessage(); fresh(); }  //=> getMessage | external stdlib java.lang.Throwable.getMessage | tags=external_super ;; fresh | unresolvable name_not_found
}
class Thirdy extends org.lib.Base {  //=> base org.lib.Base | external third_party org.lib.Base
    void t() { inherited(); }  //=> inherited | unresolvable external_base
}
