import React, { useState, useEffect } from "react";
import Button from "./Button";
export function Counter({ start = 0, label }) {
  const [n, setN] = useState(start);
  useEffect(() => { document.title = `${label}:${n}`; }, [n]);
  const onClick = () => setN((p) => p + 1);
  return (<div><Button onClick={onClick}>{label}</Button><span>{n}</span></div>);
}
export const Memo = React.memo(function Memo2() { return <i />; });
class Legacy extends React.Component { render() { return <Button disabled />; } }
export default Counter;
