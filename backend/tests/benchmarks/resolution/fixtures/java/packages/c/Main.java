package c;

import a.Util;  //=> import a:Util | internal a/Util.java::Util exact
import b.*;  //=> import b:* | unresolvable package_wildcard
import java.util.Collections;  //=> import java.util:Collections | external stdlib java.util.Collections
import a.Util.Deep;  //=> import a.Util:Deep | internal a/Util.java::Util.Deep exact

public class Main {
    void t(java.util.List<String> xs) {
        Util.ping();  //=> Util.ping | internal a/Util.java::Util.ping exact | tags=single_import_wins
        OnlyB o = new OnlyB();  //=> OnlyB | internal b/OnlyB.java::OnlyB exact | tags=constructor
        o.b();  //=> o.b | internal b/OnlyB.java::OnlyB.b exact | tags=wildcard_import
        Local.here();  //=> Local.here | internal c/Local.java::Local.here exact | tags=same_package
        Math.abs(1);  //=> Math.abs | internal c/Math.java::Math.abs exact | tags=same_package_beats_java_lang
        a.OnlyA oa = new a.OnlyA();  //=> a.OnlyA | internal a/OnlyA.java::OnlyA exact | tags=constructor,qualified_name
        oa.a();  //=> oa.a | internal a/OnlyA.java::OnlyA.a exact | tags=qualified_type
        Collections.sort(xs);  //=> Collections.sort | external stdlib java.util.Collections.sort
        java.util.Collections.sort(xs);  //=> java.util.Collections.sort | external stdlib java.util.Collections.sort | tags=qualified_name
        Deep.dive();  //=> Deep.dive | internal a/Util.java::Util.Deep.dive exact | tags=nested_import
        a.Util.ping();  //=> a.Util.ping | internal a/Util.java::Util.ping exact | tags=qualified_name
        b.Util.pong();  //=> b.Util.pong | internal b/Util.java::Util.pong exact | tags=qualified_name
        Util.pong();  //=> Util.pong | unresolvable member_not_found | tags=single_import_wins
    }
}
