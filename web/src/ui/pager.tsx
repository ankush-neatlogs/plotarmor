import { Link } from "@tanstack/react-router";
import { plural } from "../lib/format.ts";

/** The service only knows the way on, so there is a way to older records and one back to the newest. */
export function Pager({ from, next, cursor, shown, what }: { from: "/runs" | "/results"; next: string | null; cursor: string | undefined; shown: number; what: string }) {
  if (!next && !cursor) return null;
  return (
    <nav className="pager" aria-label="Pages">
      <span className="quiet">{plural(shown, what)} on this page</span>
      {cursor && <Link to={from} search={(search: object) => ({ ...search, cursor: undefined })}>Back to the newest</Link>}
      {next && <Link to={from} search={(search: object) => ({ ...search, cursor: next })}>Older {what}s</Link>}
    </nav>
  );
}
