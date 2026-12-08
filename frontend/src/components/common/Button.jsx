import { Link } from "react-router-dom";
import { Loader2 } from "lucide-react";

import { buttonClasses } from "./buttonStyles";

export function Button({ variant, size, className, loading = false, disabled, children, ...props }) {
  return (
    <button
      type="button"
      className={buttonClasses({ variant, size, className })}
      disabled={disabled || loading}
      aria-busy={loading || undefined}
      {...props}
    >
      {loading && <Loader2 size={15} className="animate-spin" aria-hidden="true" />}
      {children}
    </button>
  );
}

export function LinkButton({ variant, size, className, to, href, children, ...props }) {
  const classes = buttonClasses({ variant, size, className });
  if (href) {
    return (
      <a className={classes} href={href} target="_blank" rel="noreferrer noopener" {...props}>
        {children}
      </a>
    );
  }
  return (
    <Link className={classes} to={to} {...props}>
      {children}
    </Link>
  );
}
