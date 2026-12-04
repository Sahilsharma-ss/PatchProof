import React from "react";  //=> import react:default | external third_party react
import { Button, Icon, Panel, Props } from "./ui";  //=> import ./ui:Button | internal ui.tsx::Button exact ;; import ./ui:Icon | internal ui.tsx::Icon exact ;; import ./ui:Panel | internal ui.tsx::Panel exact ;; import ./ui:Props | internal ui.tsx::Props exact
import * as UI from "./ui";  //=> import ./ui:* | internal ui.tsx exact

export function App({ label }: Props) {
  const a = <Button label={label} />;  //=> Button | internal ui.tsx::Button exact | tags=jsx
  const b = <UI.Icon />;  //=> UI.Icon | internal ui.tsx::Icon exact | tags=jsx
  const c = <Missing />;  //=> Missing | unresolvable name_not_found | tags=jsx
  const d = <React.Fragment />;  //=> React.Fragment | external third_party react.Fragment | tags=jsx
  const p: Panel = new Panel();  //=> Panel | internal ui.tsx::Panel exact | tags=constructor
  p.render();  //=> p.render | internal ui.tsx::Panel.render inferred | tags=declared_type
  return [a, b, c, d];
}
