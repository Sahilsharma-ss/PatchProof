import { Link } from "react-router-dom";
import { ShieldCheck } from "lucide-react";

export function Logo({ to = "/", showName = true }) {
  return (
    <Link to={to} className="flex items-center gap-2 font-semibold tracking-tight" aria-label="PatchProof home">
      <span className="flex h-7 w-7 items-center justify-center rounded-md bg-fg text-bg">
        <ShieldCheck size={16} aria-hidden="true" />
      </span>
      {showName && <span className="text-[15px]">PatchProof</span>}
    </Link>
  );
}
