import { createRootRoute, createRoute, createRouter, Link, Outlet, useLocation, type ErrorComponentProps } from "@tanstack/react-router";
import { useEffect, useRef } from "react";
import type { RunFilter } from "./api/client.ts";
import { AgentsPage } from "./pages/agents.tsx";
import { DemoPage } from "./pages/demo.tsx";
import { DriftPage } from "./pages/drift.tsx";
import { CertificatePage, ClaimPage, ResultPage } from "./pages/result.tsx";
import { ResultsPage } from "./pages/results.tsx";
import { RunPage } from "./pages/run.tsx";
import { RunsPage } from "./pages/runs.tsx";
import { Empty, Problem } from "./ui/parts.ts";

/** `plotarmor show` says so in the page itself, so that no other server is asked for a demo. */
const HAS_DEMO = document.documentElement.hasAttribute("data-demo");

function Shell() {
  const path = useLocation({ select: (location) => location.pathname });
  const main = useRef<HTMLElement>(null);
  const shown = useRef(path);
  // After a move to another page the keyboard and the screen reader start at its content.
  useEffect(() => {
    if (shown.current === path) return;
    shown.current = path;
    if (!location.hash) main.current?.focus({ preventScroll: true });
  }, [path]);
  return (
    <>
      <a className="skip" href="#main" onClick={(event) => { event.preventDefault(); main.current?.focus(); }}>Skip to the content</a>
      <header className="bar">
        <Link to="/" className="wordmark"><svg viewBox="0 0 20 24" aria-hidden="true"><path d="M10 1v8M2 11.500h16M10 16v7" /></svg>PlotArmor</Link>
        <nav aria-label="Main">
          {HAS_DEMO && <Link to="/demo">Demo</Link>}
          <Link to="/" activeOptions={{ exact: true }}>Agents</Link>
          <Link to="/results" {...(path.startsWith("/certificates") && { "aria-current": "page" as const })}>Results</Link>
          <Link to="/runs">Runs</Link>
        </nav>
      </header>
      <main id="main" ref={main} tabIndex={-1}><Outlet /></main>
    </>
  );
}

const NotFound = () => <Empty title="There is no such page" whole><p>Check the address, or go to your <Link to="/">agents</Link>.</p></Empty>;

/** A record in a shape that this page does not know. Showing half of it could hide a problem. */
const Broken = ({ error, reset }: ErrorComponentProps) => <Problem error={error instanceof Error ? error : new Error(String(error))} what="this page" whole again={reset} />;

const root = createRootRoute({ component: Shell, notFoundComponent: NotFound });

const text = (value: unknown) => (typeof value === "string" && value.trim() ? value : undefined);
const one = <T extends string>(value: unknown, of: readonly T[]) => of.find((item) => item === value);

const routes = [
  createRoute({ getParentRoute: () => root, path: "/", component: AgentsPage }),
  createRoute({ getParentRoute: () => root, path: "/demo", component: DemoPage }),
  createRoute({
    getParentRoute: () => root, path: "/results", component: ResultsPage,
    validateSearch: (search): { cursor?: string | undefined } => ({ cursor: text(search.cursor) }),
  }),
  createRoute({ getParentRoute: () => root, path: "/results/$resultId", component: ResultPage }),
  createRoute({ getParentRoute: () => root, path: "/results/$resultId/$claim", component: ClaimPage }),
  createRoute({
    getParentRoute: () => root, path: "/certificates/$certificateId/drift", component: DriftPage,
    validateSearch: (search): { report?: string | undefined } => ({ report: text(search.report) }),
  }),
  createRoute({ getParentRoute: () => root, path: "/certificates/$certificateId", component: CertificatePage }),
  createRoute({
    getParentRoute: () => root, path: "/runs", component: RunsPage,
    validateSearch: (search): RunFilter & { cursor?: string | undefined } => ({
      agent: text(search.agent), version: text(search.version), plane: one(search.plane, ["build", "production"]),
      state: one(search.state, ["open", "ended"]), cursor: text(search.cursor),
    }),
  }),
  createRoute({ getParentRoute: () => root, path: "/runs/$runId", component: RunPage }),
] as const;

export const router = createRouter({
  routeTree: root.addChildren(routes),
  defaultErrorComponent: Broken,
  scrollRestoration: true,
  // Every search value is text. The router would otherwise read the version 1.40 as the number 1.4.
  parseSearch: (search) => Object.fromEntries(new URLSearchParams(search)),
  stringifySearch: (search) => {
    const set = Object.entries(search).filter(([, value]) => value !== undefined && value !== "");
    return set.length ? `?${new URLSearchParams(set.map(([name, value]) => [name, String(value)]))}` : "";
  },
});

declare module "@tanstack/react-router" {
  interface Register { router: typeof router }
}
