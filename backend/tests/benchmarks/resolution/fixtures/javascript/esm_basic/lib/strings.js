export const shout = (s) => s.toUpperCase();  //=> s.toUpperCase | unresolvable untyped_receiver
export function pad(s, n) { return s.padStart(n); }  //=> s.padStart | unresolvable untyped_receiver
