import { Dog } from "./base.js";  //=> import ./base.js:Dog | internal base.ts::Dog exact
export class Puppy extends Dog {  //=> base Dog | internal base.ts::Dog exact
  play() { this.fetch(); return this.speak(); }  //=> this.fetch | internal base.ts::Dog.fetch inferred | tags=this_call ;; this.speak | internal base.ts::Dog.speak inferred | tags=this_call
  describe() { return "puppy"; }
}
