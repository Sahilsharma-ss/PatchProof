import React from "react";  //=> import react:default | external third_party react
import Button, { Icon } from "./ui.jsx";  //=> import ./ui.jsx:default | internal ui.jsx::Button exact ;; import ./ui.jsx:Icon | internal ui.jsx::Icon exact
import * as UI from "./ui.jsx";  //=> import ./ui.jsx:* | internal ui.jsx exact
function Local() { return null; }
export function App(items) {
  const a = <Button />;  //=> Button | internal ui.jsx::Button exact | tags=jsx
  const b = <Icon name="x" />;  //=> Icon | internal ui.jsx::Icon exact | tags=jsx
  const c = <UI.Card />;  //=> UI.Card | internal ui.jsx::Card exact | tags=jsx
  const d = <Local />;  //=> Local | internal app.jsx::Local exact | tags=jsx
  const e = <Missing />;  //=> Missing | unresolvable name_not_found | tags=jsx
  const g = <React.Fragment />;  //=> React.Fragment | external third_party react.Fragment | tags=jsx
  const h = items.map((Item) => <Item />);  //=> items.map | unresolvable untyped_receiver ;; Item | unresolvable callable_value | tags=jsx
  return [a, b, c, d, e, g, h];
}
