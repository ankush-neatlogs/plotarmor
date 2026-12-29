import { describe, expect, it } from "vitest";
import { parseJson } from "../../src/api/client.ts";
import { duration, fromNow, money, plural, times } from "../../src/lib/format.ts";
import { canonical, parts, readable, short, visible } from "../../src/lib/text.ts";
import { DECISION, look, SECTION, STATUS, VERDICT } from "../../src/lib/words.ts";

describe("text from a run", () => {
  it("shows characters that are invisible or turn the text around", () => {
    expect(visible("a\u202egpj.exe\u202c")).toBe("a\\u202egpj.exe\\u202c");
    expect(visible("adm\u200bin")).toBe("adm\\u200bin");
    expect(visible("a\u0000b")).toBe("a\\u0000b");
    expect(parts("x\u200by")).toEqual([{ text: "x", hidden: false }, { text: "\\u200b", hidden: true }, { text: "y", hidden: false }]);
  });

  it("leaves ordinary text of every script alone", () => {
    for (const text of ["line\nnext\tcolumn", "👩‍💻", "❤️", "می‌خواهم", "क्‍ष", "naïve", ""]) expect(visible(text)).toBe(text);
  });

  it("tells text from a number", () => {
    expect(short("5000")).toBe('"5000"');
    expect(short(5000)).toBe("5000");
    expect(short("USD")).toBe("USD");
    expect(short("")).toBe('""');
    expect(short(null)).toBe("null");
    expect(short(" a")).toBe('" a"');
  });

  it("compares values without regard to the order of keys", () => {
    expect(canonical({ b: 1, a: { d: 2, c: 3 } })).toBe(canonical({ a: { c: 3, d: 2 }, b: 1 }));
    expect(canonical([1, 2])).not.toBe(canonical([2, 1]));
  });

  it("keeps a whole number that JavaScript would round", () => {
    const parsed = parseJson('{"id": 9007199254740993, "n": 5, "rate": 0.95}') as { id: unknown; n: number; rate: number };
    expect(parsed.n).toBe(5);
    expect(parsed.rate).toBe(0.95);
    expect(short(parsed.id)).toBe("9007199254740993");
  });

  it("makes names readable", () => expect(readable("create_refund")).toBe("Create refund"));
});

describe("numbers and time", () => {
  it("writes money exactly, and never turns an unknown amount into zero", () => {
    expect(money(18_900)).toBe("$0.0189");
    expect(money(1)).toBe("$0.000001");
    expect(money(1_234_560_000)).toBe("$1,234.56");
    expect(money(0)).toBe("$0.00");
    expect(money(null)).toBe("unknown");
    expect(money(undefined)).toBe("unknown");
  });

  it("writes durations, and rounds down so that nothing looks longer than it was", () => {
    expect(duration(0)).toBe("0 ms");
    expect(duration(999)).toBe("999 ms");
    expect(duration(1_999)).toBe("1.9 s");
    expect(duration(59_999)).toBe("59.9 s");
    expect(duration(125_000)).toBe("2 min 5 s");
    expect(duration(86_400_000)).toBe("1 day");
    expect(duration(2 * 86_400_000 + 3_600_000)).toBe("2 days 1 h");
    expect(duration(null)).toBe("unknown");
    expect(duration(-5)).toBe("unknown"); // the clock was set back
  });

  it("says how far away a time is", () => {
    const now = 1_798_459_200_000;
    expect(fromNow(now - 30_000, now)).toBe("just now");
    expect(fromNow(now - 3_600_000, now)).toBe("1 hour ago");
    expect(fromNow(now + 82 * 86_400_000, now)).toBe("in 82 days");
  });

  it("counts in words", () => {
    expect([0, 1, 2, 3].map(times)).toEqual(["not at all", "once", "twice", "3 times"]);
    expect(plural(1, "run")).toBe("1 run");
    expect(plural(1_200, "run")).toBe("1,200 runs");
  });
});

describe("marks", () => {
  it("shows a value that it does not know by its name, and never as a pass", () => {
    for (const table of [STATUS, VERDICT, SECTION]) {
      const mark = look(table, "brand_new");
      expect(mark.text).toBe("Brand new");
      expect(mark.tone).toBe("missing");
    }
    expect(look(STATUS, "constructor").tone).toBe("missing");
  });

  it("gives every status another shape and word, so that color is never needed", () => {
    const marks = Object.values(STATUS);
    expect(new Set(marks.map((mark) => mark.icon)).size).toBe(marks.length);
    expect(new Set(marks.map((mark) => mark.text)).size).toBe(marks.length);
    expect(new Set(Object.values(VERDICT).map((mark) => mark.icon)).size).toBe(3);
  });

  it("has words for every Shield decision", () => {
    const decisions = [
      "run", "replay", "refuse_conflict", "refuse_uncertain", "refuse_done",
      "refuse_limit", "refuse_not_requested", "refuse_tool", "requests_unknown", "shield_failed",
      "not_needed", "unprotected", "shield_failed",
    ] as const;
    for (const decision of decisions) {
      expect(DECISION[decision].did.text).not.toBe("");
      expect(DECISION[decision].would.text).not.toBe("");
    }
  });

  it("never says that a call was stopped when PlotArmor only watched", () => {
    for (const [name, { would }] of Object.entries(DECISION)) {
      if (!["run", "not_needed", "unprotected", "shield_failed"].includes(name)) expect(would.text).toMatch(/^Only watched/);
    }
  });
});
