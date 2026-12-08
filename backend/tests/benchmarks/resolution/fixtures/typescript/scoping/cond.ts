if (typeof window === "undefined") {
  function platform() { return "node"; }
} else {
  function platform() { return "web"; }
}
platform();  //=> platform | ambiguous cond.ts::platform@2, cond.ts::platform@4
