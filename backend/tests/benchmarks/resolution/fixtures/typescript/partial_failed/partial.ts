export function good() { return 1; }
export function alsoGood() { return good(); }  //=> good | internal partial.ts::good inferred | tags=partial_caller
const broken = ;
export function after() {}
