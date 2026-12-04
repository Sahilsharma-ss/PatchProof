package m;

import java.util.List;  //=> import java.util:List | external stdlib java.util.List
import java.util.function.Function;  //=> import java.util.function:Function | external stdlib java.util.function.Function
import static m.Consts.*;  //=> import m.Consts:* | internal m/Patterns.java::Consts exact

class Consts {
    static final int LIMIT = 3;
    static int cap(int x) { return x; }
}
class Builder {
    Builder a() { return this; }
    Builder b(int x) { return this; }
    Product build() { return new Product(); }  //=> Product | internal m/Patterns.java::Product exact | tags=constructor
}
class Product { void use() {} static Product of() { return new Product(); } }  //=> Product | internal m/Patterns.java::Product exact | tags=constructor
interface Store { void put(String k); default void putAll(List<String> ks) { ks.forEach(this::put); } }  //=> ks.forEach | external stdlib java.util.List.forEach ;; this::put | internal m/Patterns.java::Store.put inferred | tags=method_reference
class Mem implements Store {  //=> base Store | internal m/Patterns.java::Store exact
    private final Product p = Product.of();  //=> Product.of | internal m/Patterns.java::Product.of exact | tags=static_call,field_initializer
    static { Consts.cap(1); }  //=> Consts.cap | internal m/Patterns.java::Consts.cap exact | tags=static_call,static_init
    public void put(String k) { p.use(); }  //=> p.use | internal m/Patterns.java::Product.use exact | tags=field
    void t(Store s, List<String> ks, Function<String, String> fn) {
        new Builder().a().b(1).build().use();  //=> Builder | internal m/Patterns.java::Builder exact | tags=constructor ;; new Builder().a | internal m/Patterns.java::Builder.a exact | tags=constructor_receiver ;; new Builder().a().b | internal m/Patterns.java::Builder.b exact | tags=return_type ;; new Builder().a().b(1).build | internal m/Patterns.java::Builder.build exact | tags=return_type ;; new Builder().a().b(1).build().use | internal m/Patterns.java::Product.use exact | tags=return_type
        s.putAll(ks);  //=> s.putAll | internal m/Patterns.java::Store.putAll exact | tags=interface_default
        ks.forEach(Product::of);  //=> ks.forEach | external stdlib java.util.List.forEach ;; Product::of | internal m/Patterns.java::Product.of inferred | tags=method_reference
        ks.stream().map(String::valueOf);  //=> ks.stream | external stdlib java.util.List.stream ;; ks.stream().map | unresolvable untyped_receiver | tags=generic_result ;; String::valueOf | external stdlib java.lang.String.valueOf | tags=method_reference
        Function<String, Mem> f = Mem::new;  //=> Mem::new | internal m/Patterns.java::Mem exact | tags=method_reference,constructor_reference
        fn.apply("x");  //=> fn.apply | external stdlib java.util.function.Function.apply
        int c = LIMIT + cap(2);  //=> cap | internal m/Patterns.java::Consts.cap exact | tags=static_import
        ks.forEach(x -> this.put(x));  //=> ks.forEach | external stdlib java.util.List.forEach ;; this.put | internal m/Patterns.java::Mem.put exact | tags=this_call
        (s == null ? this : s).put("x");  //=> (s == null ? this : s).put | unresolvable untyped_receiver | tags=conditional_receiver
        put("y");  //=> put | internal m/Patterns.java::Mem.put exact | tags=implicit_this
        s.put(null);  //=> s.put | internal m/Patterns.java::Store.put exact | tags=interface_dispatch
        shadow(null);  //=> shadow | internal m/Patterns.java::Mem.shadow exact | tags=implicit_this
    }
    void shadow(Product p) { p.use(); }  //=> p.use | internal m/Patterns.java::Product.use exact | tags=parameter_shadows_field
}
