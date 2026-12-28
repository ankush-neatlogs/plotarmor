import { useQueryClient, type UseQueryResult } from "@tanstack/react-query";
import { useEffect, useState, type FormEvent, type ReactNode } from "react";
import { ApiError, hasKey, setKey } from "../api/client.ts";
import { readAgain } from "../api/queries.ts";
import type { IconName } from "../lib/words.ts";
import { Icon } from "./basics.tsx";

export const Loading = ({ what }: { what: string }) => <p className="loading" role="status">Loading {what}</p>;

/** `whole`: the notice is all there is on the page, so its title is the title of the page. */
export const Empty = ({ title, whole, children }: { title: string; whole?: boolean; children: ReactNode }) => (
  <div className="notice"><Title whole={whole}>{title}</Title><div>{children}</div></div>
);

const Title = ({ whole, icon, children }: { whole?: boolean | undefined; icon?: IconName; children: string }) => {
  const Heading = whole ? "h1" : "h2";
  return <Heading>{icon && <><Icon name={icon} /> </>}{children}{whole && <PageTitle>{children}</PageTitle>}</Heading>;
};

function PageTitle({ children }: { children: string }) {
  useTitle(children);
  return null;
}

/** Something could not be shown. It says what happened, and what to do. */
export function Problem({ error, what, again, whole }: { error: Error; what: string; again?: () => void; whole?: boolean | undefined }) {
  const kind = error instanceof ApiError ? error.kind : "unreadable";
  const message = error instanceof ApiError ? error.message : "The answer does not have the expected shape. The service may be newer than this page.";
  if (kind === "no_key") return <KeyForm message={message} whole={whole} />;
  const title = {
    offline: "The service cannot be reached",
    not_permitted: `You may not see ${what}`,
    not_found: "Not found",
    refused: `The service did not give ${what}`,
    failed: `The service could not give ${what}`,
    unreadable: `This page cannot read ${what}`,
  }[kind];
  return (
    <div className="notice" data-tone={kind === "not_permitted" || kind === "not_found" ? "plain" : "bad"} role="alert">
      <Title whole={whole} icon={kind === "not_permitted" ? "lock" : "bang"}>{title}</Title>
      <p>{message}</p>
      {kind === "not_permitted" && <p>Ask the owner of this project for a key with the scope “read”.</p>}
      {kind === "not_found" && <p>It may also belong to another project. Check the address and the key.</p>}
      <p className="actions">
        {again && kind !== "not_permitted" && kind !== "not_found" && <button type="button" onClick={again}>Try again</button>}
        {(kind === "not_permitted" || kind === "not_found") && hasKey() && <ForgetKey />}
      </p>
    </div>
  );
}

export function ForgetKey() {
  const client = useQueryClient();
  return <button type="button" onClick={() => { setKey(null); client.clear(); location.reload(); }}>Use another key</button>;
}

function KeyForm({ message, whole }: { message: string; whole: boolean | undefined }) {
  const client = useQueryClient();
  const [key, change] = useState("");
  const submit = (event: FormEvent) => {
    event.preventDefault();
    setKey(key.trim());
    void readAgain(client);
  };
  return (
    <form className="notice" onSubmit={submit}>
      <Title whole={whole} icon="lock">Enter a key to read this project</Title>
      <p>{message}</p>
      <label htmlFor="key">API key with the scope “read”</label>
      <div className="row">
        <input id="key" type="password" autoComplete="off" spellCheck={false} required value={key} onChange={(event) => change(event.target.value)} />
        <button type="submit">Use this key</button>
      </div>
      <p className="quiet">It is kept in this tab and forgotten when you close it.</p>
    </form>
  );
}

/** The four states of a request. `children` gets the data. */
export function Async<T>({ query, what, whole, children }: { query: UseQueryResult<T>; what: string; whole?: boolean; children: (data: T) => ReactNode }) {
  if (query.data !== undefined) {
    return (
      <>
        {query.isError && (
          <p className="stale" role="status"><Icon name="bang" /> This may be out of date: {what} could not be read again.
            {" "}<button type="button" className="link" onClick={() => void query.refetch()}>Try again</button></p>
        )}
        {children(query.data)}
      </>
    );
  }
  if (query.isError) return <Problem error={query.error} what={what} whole={whole} again={() => void query.refetch()} />;
  return <Loading what={what} />;
}

/** The title of the browser tab. */
export function useTitle(title: string) {
  useEffect(() => { document.title = title === "PlotArmor" ? title : `${title} · PlotArmor`; }, [title]);
}
