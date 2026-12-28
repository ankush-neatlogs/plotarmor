import { useLocation } from "@tanstack/react-router";
import { useEffect } from "react";

/** Go to the part of the page that the address names, and open it. It loads after the page does. */
export function useHash(ready: boolean) {
  const hash = useLocation({ select: (location) => location.hash });
  useEffect(() => {
    if (!ready || !hash) return;
    const node = document.getElementById(hash);
    if (!node) return;
    if (node instanceof HTMLDetailsElement) node.open = true;
    const target = node.querySelector<HTMLElement>("summary") ?? node;
    if (!(node instanceof HTMLDetailsElement)) node.tabIndex = -1;
    node.scrollIntoView({ block: node instanceof HTMLDetailsElement ? "center" : "start" });
    (node instanceof HTMLDetailsElement ? target : node).focus({ preventScroll: true });
  }, [ready, hash]);
}


