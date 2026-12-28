import { readdirSync, readFileSync } from "node:fs";
import Ajv from "ajv/dist/2020.js";
import { describe, expect, it } from "vitest";
import { answer, examples } from "../../mock/api.ts";
import { makeTypes, SCHEMAS, TYPES } from "../../scripts/make-types.ts";

const ajv = new Ajv({ strict: false });
const schemaOf = (name: string) => ajv.compile(JSON.parse(readFileSync(`${SCHEMAS}/${name}.schema.json`, "utf8")));

describe("contracts", () => {
  it("has types that match the schemas", () => {
    expect(readFileSync(TYPES, "utf8"), "run `npm run types`").toBe(makeTypes(SCHEMAS));
  });

  it.each([
    ["assessment", examples.assessments],
    ["signed-certificate", examples.certificates],
    ["certificate", examples.certificates.map((item) => JSON.parse(item.payload))],
    ["revocation", examples.revocations],
    ["drift", examples.drift_reports],
    ["action-receipt", examples.action_receipts],
    ["claim-receipt", examples.claim_receipts],
    ["passport", examples.passports],
    ["run-result", Object.values(examples.results)],
    ["event", Object.values(examples.events).flat()],
  ])("has %s examples that match their schema", (name, records: readonly unknown[]) => {
    const valid = schemaOf(name);
    expect(records.length).toBeGreaterThan(0);
    for (const record of records) expect(valid(record), JSON.stringify(valid.errors)).toBe(true);
  });

  it("answers in pages that can be followed to the end", () => {
    const ids: string[] = [];
    let cursor: string | null = null;
    do {
      const url: URL = new URL("http://mock/v1/passports?limit=7");
      if (cursor) url.searchParams.set("cursor", cursor);
      const body = answer("GET", url).body as { records: { run_id: string }[]; next_cursor: string | null };
      expect(body.records.length).toBeLessThanOrEqual(7);
      ids.push(...body.records.map((record) => record.run_id));
      cursor = body.next_cursor;
    } while (cursor);
    expect(new Set(ids).size).toBe(examples.passports.length);
    expect(answer("GET", new URL("http://mock/v1/passports?cursor=zzz")).status).toBe(400);
  });

  it("is only used by the tests and the development server", () => {
    const sources = readdirSync("src", { recursive: true, encoding: "utf8" }).filter((name) => /\.tsx?$/.test(name));
    for (const name of sources) expect(readFileSync(`src/${name}`, "utf8"), name).not.toMatch(/mock\/|examples\.json/);
  });
});
