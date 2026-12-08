"""Java knowledge that is data: the public types of java.lang, primitive types, and the packages that belong to the JDK."""
from __future__ import annotations

PRIMITIVES = frozenset({"byte", "short", "int", "long", "float", "double", "boolean", "char", "void"})
WIDENING = {"byte": ("short", "int", "long", "float", "double"), "short": ("int", "long", "float", "double"),
            "char": ("int", "long", "float", "double"), "int": ("long", "float", "double"), "long": ("float", "double"),
            "float": ("double",), "double": (), "boolean": (), "void": ()}
BOXES = {"byte": "Byte", "short": "Short", "int": "Integer", "long": "Long", "float": "Float", "double": "Double",
         "boolean": "Boolean", "char": "Character"}

# Every public top-level type of java.lang (Java 21): always visible without an import unless the program declares its own.
JAVA_LANG = frozenset("""
AbstractMethodError Appendable ArithmeticException ArrayIndexOutOfBoundsException ArrayStoreException AssertionError
AutoCloseable Boolean BootstrapMethodError Byte CharSequence Character Class ClassCastException ClassCircularityError
ClassFormatError ClassLoader ClassNotFoundException ClassValue Cloneable CloneNotSupportedException Comparable Compiler
Deprecated Double Enum EnumConstantNotPresentException Error Exception ExceptionInInitializerError Float
FunctionalInterface IllegalAccessError IllegalAccessException IllegalArgumentException IllegalCallerException
IllegalMonitorStateException IllegalStateException IllegalThreadStateException IncompatibleClassChangeError
IndexOutOfBoundsException InheritableThreadLocal InstantiationError InstantiationException Integer InternalError
InterruptedException Iterable LayerInstantiationException LinkageError Long Math MatchException Module ModuleLayer
NegativeArraySizeException NoClassDefFoundError NoSuchFieldError NoSuchFieldException NoSuchMethodError
NoSuchMethodException NullPointerException Number NumberFormatException Object OutOfMemoryError Override Package
Process ProcessBuilder ProcessHandle Readable Record ReflectiveOperationException Runnable Runtime RuntimeException
RuntimePermission SafeVarargs ScopedValue SecurityException SecurityManager Short StackOverflowError StackTraceElement
StackWalker StrictMath String StringBuffer StringBuilder StringIndexOutOfBoundsException StringTemplate SuppressWarnings
System Thread ThreadDeath ThreadGroup ThreadLocal Throwable TypeNotPresentException UnknownError
UnsatisfiedLinkError UnsupportedClassVersionError UnsupportedOperationException VerifyError VirtualMachineError Void
WrongThreadException
""".split())

JDK_ROOTS = ("java.", "javax.", "jdk.", "sun.", "com.sun.")
OBJECT_METHODS = frozenset({"toString", "equals", "hashCode", "getClass", "notify", "notifyAll", "wait", "clone", "finalize"})
ENUM_STATIC = frozenset({"values", "valueOf"})
ENUM_METHODS = frozenset({"name", "ordinal", "compareTo", "getDeclaringClass", "describeConstable"})


def origin_of(fqn: str) -> str:
    """`stdlib` for the JDK, `third_party` for anything else outside the repository."""
    return "stdlib" if fqn.startswith(JDK_ROOTS) else "third_party"


# Members of the JDK supertypes that repository classes most often extend or implement. A name that is not in the set of a
# KNOWN external supertype cannot come from it, so such a supertype does not make the lookup incomplete; an external supertype
# that is not listed here (a third-party class, a rarer JDK type) does. (name -> methods, direct supertypes)
_THROWABLE = {"getMessage", "getLocalizedMessage", "getCause", "initCause", "printStackTrace", "fillInStackTrace",
              "getStackTrace", "setStackTrace", "addSuppressed", "getSuppressed", "toString"}
JDK_TYPES: dict[str, tuple[frozenset[str], tuple[str, ...]]] = {
    "java.lang.Object": (OBJECT_METHODS, ()),
    "java.lang.Runnable": (frozenset({"run"}), ()),
    "java.lang.Comparable": (frozenset({"compareTo"}), ()),
    "java.io.Serializable": (frozenset(), ()),
    "java.lang.Cloneable": (frozenset(), ()),
    "java.lang.AutoCloseable": (frozenset({"close"}), ()),
    "java.io.Closeable": (frozenset({"close"}), ("java.lang.AutoCloseable",)),
    "java.lang.Iterable": (frozenset({"iterator", "forEach", "spliterator"}), ()),
    "java.util.Iterator": (frozenset({"hasNext", "next", "remove", "forEachRemaining"}), ()),
    "java.util.concurrent.Callable": (frozenset({"call"}), ()),
    "java.util.function.Supplier": (frozenset({"get"}), ()),
    "java.util.function.Consumer": (frozenset({"accept", "andThen"}), ()),
    "java.util.function.Function": (frozenset({"apply", "andThen", "compose"}), ()),
    "java.util.function.Predicate": (frozenset({"test", "and", "or", "negate"}), ()),
    "java.util.Comparator": (frozenset({"compare", "reversed", "thenComparing"}), ()),
    "java.lang.Throwable": (frozenset(_THROWABLE), ()),
    "java.lang.Exception": (frozenset(), ("java.lang.Throwable",)),
    "java.lang.RuntimeException": (frozenset(), ("java.lang.Exception",)),
    "java.lang.Error": (frozenset(), ("java.lang.Throwable",)),
    "java.lang.IllegalArgumentException": (frozenset(), ("java.lang.RuntimeException",)),
    "java.lang.IllegalStateException": (frozenset(), ("java.lang.RuntimeException",)),
    "java.io.IOException": (frozenset(), ("java.lang.Exception",)),
    "java.lang.Enum": (frozenset({"name", "ordinal", "compareTo", "getDeclaringClass", "describeConstable"}), ()),
    "java.lang.Record": (frozenset(), ()),
}
for _n in ("Exception", "RuntimeException", "IllegalArgumentException", "IllegalStateException", "Error"):
    pass


def jdk_members(fqn: str) -> "frozenset[str] | None":
    """All method names a known JDK supertype provides (itself and its supertypes, plus Object's); None when not listed."""
    entry = JDK_TYPES.get(fqn)
    if entry is None:
        return None
    names = set(entry[0]) | set(OBJECT_METHODS)
    for sup in entry[1]:
        sub = jdk_members(sup)
        if sub is None:
            return None
        names |= sub
    return frozenset(names)


# Supertypes of common JDK classes, for deciding which overload is more specific and which argument fits which parameter.
EXT_SUPERS: dict[str, frozenset[str]] = {
    "java.lang.String": frozenset({"java.lang.CharSequence", "java.lang.Comparable", "java.io.Serializable"}),
    "java.lang.Integer": frozenset({"java.lang.Number", "java.lang.Comparable", "java.io.Serializable"}),
    "java.lang.Long": frozenset({"java.lang.Number", "java.lang.Comparable", "java.io.Serializable"}),
    "java.lang.Double": frozenset({"java.lang.Number", "java.lang.Comparable", "java.io.Serializable"}),
    "java.lang.Float": frozenset({"java.lang.Number", "java.lang.Comparable", "java.io.Serializable"}),
    "java.lang.Short": frozenset({"java.lang.Number", "java.lang.Comparable", "java.io.Serializable"}),
    "java.lang.Byte": frozenset({"java.lang.Number", "java.lang.Comparable", "java.io.Serializable"}),
    "java.lang.Boolean": frozenset({"java.lang.Comparable", "java.io.Serializable"}),
    "java.lang.Character": frozenset({"java.lang.Comparable", "java.io.Serializable"}),
    "java.lang.Number": frozenset({"java.io.Serializable"}),
    "java.lang.CharSequence": frozenset(),
    "java.lang.Object": frozenset(),
}


def ext_relation(a: str, b: str) -> str:
    """How external type `a` relates to `b`: SAME | SUB | NOT (both known, unrelated) | UNKNOWN (cannot tell)."""
    if a == b:
        return "SAME"
    if b == "java.lang.Object" and a != "java.lang.Object":
        return "SUB"
    if a in EXT_SUPERS and b in EXT_SUPERS:
        return "SUB" if b in EXT_SUPERS[a] else "NOT"
    return "UNKNOWN"
