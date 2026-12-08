package z;

import java.io.Serializable;  //=> import java.io:Serializable | external stdlib java.io.Serializable
import java.util.*;  //=> import java.util:* | external stdlib java.util

interface I1 { void a(); }
interface I2 extends I1 { void b(); }  //=> base I1 | internal z/Bases.java::I1 exact
interface I3 extends I1, I2, Serializable {}  //=> base I1 | internal z/Bases.java::I1 exact ;; base I2 | internal z/Bases.java::I2 exact ;; base Serializable | external stdlib java.io.Serializable
abstract class Root implements I1 {}  //=> base I1 | internal z/Bases.java::I1 exact
class Mid extends Root implements I2, Comparable<Mid> {  //=> base Root | internal z/Bases.java::Root exact ;; base I2 | internal z/Bases.java::I2 exact ;; base Comparable | external stdlib java.lang.Comparable
    public void a() {}
    public void b() {}
    public int compareTo(Mid o) { return 0; }
}
class Leaf extends Mid {  //=> base Mid | internal z/Bases.java::Mid exact
    void t() { a(); b(); compareTo(this); }  //=> a | internal z/Bases.java::Mid.a exact | tags=inherited ;; b | internal z/Bases.java::Mid.b exact | tags=inherited ;; compareTo | internal z/Bases.java::Mid.compareTo exact | tags=inherited
}
class MyList extends ArrayList<String> {  //=> base ArrayList | external stdlib java.util.ArrayList
    void t() { size(); }  //=> size | unresolvable external_base | tags=unlisted_jdk_super
}
enum Mode implements I1 {  //=> base I1 | internal z/Bases.java::I1 exact
    X; public void a() {}  //=> Mode | internal z/Bases.java::Mode exact | tags=enum_constant
}
class Holder {
    static class Nest extends Root {}  //=> base Root | internal z/Bases.java::Root exact
    class Inn implements I2 { public void a() {} public void b() {} }  //=> base I2 | internal z/Bases.java::I2 exact
}
