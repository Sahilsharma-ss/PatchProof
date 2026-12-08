export * from "./a.js";  //=> import ./a.js:* | internal barrel/a.ts exact
export { b1 as renamedB, b2 } from "./b.js";  //=> import ./b.js:b1 | internal barrel/b.ts::b1 exact ;; import ./b.js:b2 | internal barrel/b.ts::b2 exact
export * as nsc from "./c.js";  //=> import ./c.js:* | internal barrel/c.ts exact
export { default as Dflt } from "./d.js";  //=> import ./d.js:default | internal barrel/d.ts::dd exact
