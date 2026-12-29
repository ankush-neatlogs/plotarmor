import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { expect, it } from "vitest";
import type { Report } from "../../src/lib/report.ts";
import { ToAdd } from "../../src/pages/report.tsx";

const shown = (...to_add: Report["to_add"]) => renderToStaticMarkup(createElement(ToAdd, { report: { to_add } as unknown as Report }));
const text = (html: string, tag: string) => [...html.matchAll(new RegExp(`<${tag}[ >].*?</${tag}>`, "gs"))].map(([item]) => item.replace(/<[^>]*>/g, ""));

it("draws a box for a line to add, and none for a point that no line closes", () => {
  const html = shown(
    { why: "This says what it returns.", line: "output_schema={}," },
    { why: "No line closes this. As long as it is open, there is no PASS.", line: "" },
    { why: "Nor this.", line: "" },
  );
  expect(text(html, "p")).toEqual(["This says what it returns.", "No line closes this. As long as it is open, there is no PASS.", "Nor this."]);
  expect(text(html, "pre")).toEqual(["output_schema={},"]);
  expect(shown()).toBe("");
});
