import { displayName } from "./display.js";

export function renderUsers(users) {
  return users.map((u) => `<li>${displayName(u)}</li>`).join("");
}
