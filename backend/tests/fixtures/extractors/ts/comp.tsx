import React, { FC, useState } from "react";
interface Props { title: string; onClose?: () => void }
export const Modal: FC<Props> = ({ title, onClose }) => {
  const [open, setOpen] = useState<boolean>(true);
  return <div onClick={() => setOpen(false)}>{title}<Child<string> value="x" /></div>;
};
function Child<T>({ value }: { value: T }) { return <span>{String(value)}</span>; }
export default Modal;
