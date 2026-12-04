export class Repo {
  save(x: number): void {}
  load(): string { return ""; }
  static create(): Repo { return new Repo(); }  //=> Repo | internal lib.ts::Repo exact | tags=constructor
}
export interface IStore { put(k: string): void; get(k: string): string; }
export class Store implements IStore {  //=> base IStore | internal lib.ts::IStore exact
  put(k: string): void {}
  get(k: string): string { return k; }
}
export function makeRepo(): Repo { return new Repo(); }  //=> Repo | internal lib.ts::Repo exact | tags=constructor
export type Maybe = Repo | null;
export enum Mode { A, B }
export namespace Util {
  export function twice(n: number): number { return n * 2; }
  export namespace Deep { export function leaf() {} }
}
export abstract class Shape {
  abstract area(): number;
  describe(): string { return String(this.area()); }  //=> String | external builtin String ;; this.area | internal lib.ts::Shape.area inferred | tags=this_call
}
export class Square extends Shape {  //=> base Shape | internal lib.ts::Shape exact
  area(): number { return 4; }
}
export function over(a: string): string;
export function over(a: number): number;
export function over(a: any): any { return a; }
export class Box {
  put(a: string): void;
  put(a: number): void;
  put(a: any): void {}
}
