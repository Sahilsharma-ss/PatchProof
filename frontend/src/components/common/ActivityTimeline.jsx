import { Link } from "react-router-dom";
import { CheckCircle2, CircleDot, XCircle } from "lucide-react";

import { fullDate, timeAgo } from "../../utils/format";

const ICONS = {
  success: [CheckCircle2, "text-success"],
  danger: [XCircle, "text-danger"],
  info: [CircleDot, "text-info"],
};

/** events: [{ id, tone, title, detail?, at (ISO), to? }] already sorted newest first. */
export function ActivityTimeline({ events }) {
  return (
    <ol className="relative space-y-4 border-l border-line pl-5">
      {events.map((e) => {
        const [Icon, color] = ICONS[e.tone] || ICONS.info;
        const body = (
          <>
            <div className="text-sm">{e.title}</div>
            {e.detail && <div className="break-words text-xs text-muted">{e.detail}</div>}
            <time dateTime={e.at} title={fullDate(e.at)} className="text-xs text-subtle">{timeAgo(e.at)}</time>
          </>
        );
        return (
          <li key={e.id} className="relative">
            <span className="absolute -left-[27px] top-0.5 rounded-full bg-bg">
              <Icon size={15} className={color} aria-hidden="true" />
            </span>
            {e.to ? <Link to={e.to} className="block hover:text-brand">{body}</Link> : body}
          </li>
        );
      })}
    </ol>
  );
}
