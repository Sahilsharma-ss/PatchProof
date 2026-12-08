class Engine {
  start() { return 1; }
  static create() { return new Engine(); }  //=> Engine | internal lib/klass.js::Engine exact | tags=constructor
}
module.exports = Engine;
