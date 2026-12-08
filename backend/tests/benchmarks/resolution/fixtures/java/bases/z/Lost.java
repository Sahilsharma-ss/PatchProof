package z;

class Lost extends Missing {  //=> base Missing | unresolvable name_not_found
    void t() { whatever(); }  //=> whatever | unresolvable mro_incomplete
}
