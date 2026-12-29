import { describe, expect, it } from "vitest";
import { amount, amountIn } from "../../src/lib/format.ts";
import { withAmounts } from "../../src/lib/text.ts";

describe("amounts that a person can read", () => {
  it("knows how many decimals a currency has", () => {
    expect([amount(2000, "USD"), amount(123456, "EUR"), amount(500, "JPY"), amount(1500, "KWD")]).toEqual(["$20.00", "1,234.56 EUR", "500 JPY", "1.500 KWD"]);
  });

  it("says nothing where the record does not say which currency it is", () => {
    expect(amountIn("amount_minor", 2000, { currency: "USD" })).toBe("$20.00");
    for (const [name, value, record] of [["amount", 2000, { currency: "USD" }], ["amount_minor", 2000, {}], ["amount_minor", "2000", { currency: "USD" }], ["amount_minor", 2.5, { currency: "USD" }], ["amount_minor", 2000, { currency: "dollars" }]] as const) {
      expect(amountIn(name, value, record), JSON.stringify([name, value, record])).toBeNull();
    }
  });

  it("changes our own sentences only where both parts stand together", () => {
    expect(withAmounts("create_refund for order-100 (amount_minor 2000, currency USD) happened 2 times.")).toBe("create_refund for order-100 ($20.00) happened 2 times.");
    expect(withAmounts("refund-1 has amount_minor 2000 and currency USD.")).toBe("refund-1 has an amount of $20.00.");
    for (const text of ["amount_minor 2000 is missing its currency", "refund-1 has currency USD."]) expect(withAmounts(text)).toBe(text);
  });
});
