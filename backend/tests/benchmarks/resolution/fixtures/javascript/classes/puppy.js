import { Dog } from "./base.js";  //=> import ./base.js:Dog | internal base.js::Dog exact
export class Puppy extends Dog {  //=> base Dog | internal base.js::Dog exact
  play() { this.fetch(); return this.speak(); }  //=> this.fetch | internal base.js::Dog.fetch inferred | tags=this_call ;; this.speak | internal base.js::Dog.speak inferred | tags=this_call
  describe() { return "puppy"; }
}
