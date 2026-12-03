describe("x", () => {});  //=> describe | unresolvable name_not_found
function boot() {
  window.alert("x");  //=> window.alert | external builtin window.alert
  document.getElementById("a");  //=> document.getElementById | external builtin document.getElementById
  fetch("/api");  //=> fetch | external builtin fetch
  process.exit(1);  //=> process.exit | external builtin process.exit
  unknownGlobal();  //=> unknownGlobal | unresolvable name_not_found
  new Promise(() => {});  //=> Promise | external builtin Promise | tags=constructor
  Promise.resolve(1).then(() => 2);  //=> Promise.resolve | external builtin Promise.resolve ;; Promise.resolve(1).then | unresolvable untyped_receiver
  Object.keys({});  //=> Object.keys | external builtin Object.keys
  [1, 2].map((x) => x);  //=> [1, 2].map | external builtin Array.prototype.map | tags=external_receiver_type
}
