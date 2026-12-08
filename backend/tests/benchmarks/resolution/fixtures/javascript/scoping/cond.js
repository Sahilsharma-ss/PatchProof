if (typeof window === "undefined") {
  function platform() { return "node"; }
} else {
  function platform() { return "web"; }
}
platform();  //=> platform | ambiguous cond.js::platform@2, cond.js::platform@4
