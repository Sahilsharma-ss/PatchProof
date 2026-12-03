/// <reference types="node" />
import type { Config } from "./config";
import { Repo, type Opts } from "./repo";
import fs = require("fs");
import Default, * as ns from "lib";

export interface User<T extends object = {}> extends Base, Other<T> {
  id: number;
  name?: string;
  readonly tags: string[];
  [key: string]: unknown;
  greet(who: string): void;
  onChange: (v: T) => void;
}

export type Id = string | number;
export type Mapper<T, R> = (x: T) => R;
type Hidden = { a: 1 };

export enum Role { Admin = "admin", User = "user" }
export const enum Flag { A = 1, B = 2 }
declare const VERSION: string;
declare function legacy(x: number): void;
declare module "ext" { export function ext(): void; }

export namespace Util {
  export function clamp(n: number): number { return Math.min(n, 1); }
  export const MAX = 10;
}

@Injectable({ providedIn: "root" })
export class UserService<T extends User> extends BaseService implements Disposable, Other {
  private static instances = 0;
  protected readonly cache = new Map<number, T>();
  public name!: string;
  @Input() label?: string;
  constructor(private repo: Repo, public readonly cfg: Config, opts?: Opts) {
    super();
    UserService.instances++;
  }
  get size(): number { return this.cache.size; }
  set size(v: number) { this.cache.clear(); }
  async find(id: number): Promise<T | undefined> {
    const u = await this.repo.get<T>(id);
    return u as T;
  }
  find2(id: string): void;
  find2(id: number): void;
  find2(id: any): void { this.log(id); }
  abstractLike?(): void;
  private log(msg: unknown): void { console.log(msg); }
  [Symbol.dispose]() {}
}

export abstract class Shape {
  abstract area(): number;
  describe(): string { return `${this.area()}`; }
}

export function identity<T>(x: T): T { return x; }
export const pick = <K extends keyof User>(u: User, k: K): User[K] => u[k];
export default function main(argv: string[] = []): number { return argv.length satisfies number; }
export = Util;
