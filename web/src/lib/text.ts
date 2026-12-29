// Text from a run is untrusted. React only ever makes text of it. This file takes care of characters
// that are invisible or change the direction of the text, and could make a record read as another one.

import { amount } from "./format.ts";

// Joiners and variation selectors stay where they belong: in emoji, and in scripts such as Arabic and
// Hindi that need them. A soft hyphen is always shown.
const DECEPTIVE = new RegExp(
  [
    "(?![\\t\\n]|\\r\\n)\\p{Cc}",
    "[\\u2028\\u2029]",
    "(?![\\u200c\\u200d\\ufe0e\\ufe0f])\\p{Default_Ignorable_Code_Point}",
    "(?<!\\p{Extended_Pictographic})(?!\\ufe0f\\u20e3)[\\ufe0e\\ufe0f]",
    "(?<!\\p{Extended_Pictographic}|\\p{Emoji_Modifier}|\\ufe0f|(?![\\p{Script=Latin}\\p{Script=Greek}\\p{Script=Cyrillic}])[\\p{L}\\p{M}])[\\u200c\\u200d]",
  ].join("|"),
  "gu",
);

export type Part = { readonly text: string; readonly hidden: boolean };

const code = (char: string) => {
  const hex = char.codePointAt(0)!.toString(16);
  return hex.length > 4 ? `\\u{${hex}}` : `\\u${hex.padStart(4, "0")}`;
};

/** The text in pieces. A `hidden` piece is the code of a character that would not be seen. */
export function parts(text: string): Part[] {
  const out: Part[] = [];
  let from = 0;
  for (const match of text.matchAll(DECEPTIVE)) {
    if (match.index > from) out.push({ text: text.slice(from, match.index), hidden: false });
    out.push({ text: code(match[0]), hidden: true });
    from = match.index + match[0].length;
  }
  if (from < text.length) out.push({ text: text.slice(from), hidden: false });
  return out;
}

/** The same as one string, for a title or a label. */
export const visible = (text: string) => parts(text).map((part) => part.text).join("");

/** A JSON value on one line. Text is shown bare, unless that would hide that it is text, as with "5000". */
export function short(value: unknown): string {
  if (typeof value !== "string") return JSON.stringify(value) ?? "undefined";
  if (value.trim() !== value || value === "") return JSON.stringify(value);
  try {
    JSON.parse(value);
    return JSON.stringify(value);
  } catch {
    return value;
  }
}

/** The same text for the same value, whatever the order of its keys. */
export function canonical(value: unknown): string {
  return JSON.stringify(value, (_key, item: unknown) =>
    item && typeof item === "object" && !Array.isArray(item)
      ? Object.fromEntries(Object.entries(item).sort(([a], [b]) => (a < b ? -1 : 1)))
      : item,
  ) ?? "undefined";
}

/** The text with the numbers that the page gives to calls in place of their ids. */
export function withNames(text: string, names: ReadonlyMap<string, string>): string {
  const named = text.replace(/\b[\w-]+\b/g, (word) => names.get(word) ?? word);
  return shortIds(named === text ? text : named.charAt(0).toUpperCase() + named.slice(1));
}

/** Our own sentences name an amount by its fields. A person reads "$20.00" faster than "amount_minor 2000, currency USD". */
export const withAmounts = (text: string) => text
  .replace(/\b\w+_minor (\d+), currency ([A-Z]{3})\b/g, (_whole, minor: string, currency: string) => amount(Number(minor), currency))
  .replace(/\bhas \w+_minor (\d+) and currency ([A-Z]{3})\b/g, (_whole, minor: string, currency: string) => `has an amount of ${amount(Number(minor), currency)}`);

/** Ids of runs and calls, cut so that they can still be told apart in a list. Nothing else is cut: another
 * long number could be the evidence. */
export const shortIds = (text: string) => text.replace(/\b((?:run|call|toolcert)-[0-9a-f]{8})[0-9a-f]{8,}\b/g, "$1…");

/** `create_refund` as "Create refund". */
export function readable(name: string): string {
  const words = name.replaceAll(/[_-]+/g, " ").trim();
  return words.charAt(0).toUpperCase() + words.slice(1);
}
