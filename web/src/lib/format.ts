// Numbers, money and time. An unknown value never becomes a zero or a blank: it is the word "unknown".

export const UNKNOWN = "unknown";

export const number = (value: number) => value.toLocaleString("en-US", { maximumFractionDigits: 6 });

/** Rounded towards the middle, so that 99.6% never reads as all, and 0.4% never as none. */
export function percent(share: number): string {
  const rounded = Math.round(share * 100);
  return `${share < 1 ? Math.min(rounded, 99) : rounded}%`.replace(/^0%$/, share > 0 ? "under 1%" : "0%");
}

export const plural = (n: number, one: string, many = `${one}s`) => `${number(n)} ${n === 1 ? one : many}`;

export const times = (n: number) => (n === 0 ? "not at all" : n === 1 ? "once" : n === 2 ? "twice" : `${number(n)} times`);

/** Millionths of a US dollar, exact: 18900 is $0.0189. */
export function money(microusd: number | null | undefined): string {
  if (microusd === null || microusd === undefined) return UNKNOWN;
  const micro = BigInt(microusd);
  const rest = String(micro % 1_000_000n).padStart(6, "0").replace(/0+$/, "").padEnd(2, "0");
  return `$${(micro / 1_000_000n).toLocaleString("en-US")}.${rest}`;
}

/** Smallest units, such as cents, as the amount that a person knows: 2000 is $20.00, and 500 yen stay 500 JPY. */
export function amount(minor: number, currency: string): string {
  const digits = new Intl.NumberFormat("en-US", { style: "currency", currency }).resolvedOptions().maximumFractionDigits ?? 2;
  const value = (minor / 10 ** digits).toLocaleString("en-US", { minimumFractionDigits: digits, maximumFractionDigits: digits });
  return currency === "USD" ? `$${value}` : `${value} ${currency}`;
}

/** The amount in a field such as `amount_minor`, if the record beside it names the currency. */
export function amountIn(name: string, value: unknown, record: Readonly<Record<string, unknown>>): string | null {
  const { currency } = record;
  if (!name.endsWith("_minor") || !Number.isSafeInteger(value) || typeof currency !== "string" || !/^[A-Z]{3}$/.test(currency)) return null;
  return amount(value as number, currency);
}

/** The time between two records. An imported record may have no time. */
export const between = (from: number | null | undefined, to: number | null | undefined): number | null =>
  from === null || from === undefined || to === null || to === undefined ? null : to - from;

/** The same as the sentences of a report write it, so that one number does not look like two. */
export const dollars = (microusd: number) => (microusd / 1e6).toLocaleString("en-US", { style: "currency", currency: "USD", minimumFractionDigits: 4, maximumFractionDigits: 4 });

export function duration(ms: number | null | undefined): string {
  // A clock can be set back while a run goes on. Such a length is not known.
  if (ms === null || ms === undefined || ms < 0) return UNKNOWN;
  if (ms < 1_000) return `${ms} ms`;
  if (ms < 60_000) return `${Math.floor(ms / 100) / 10} s`;
  const units: [number, string][] = [[86_400_000, "day"], [3_600_000, "h"], [60_000, "min"], [1_000, "s"]];
  const first = units.findIndex(([size]) => ms >= size);
  const [size, name] = units[first]!;
  const [smaller, smallerName] = units[first + 1] ?? [1, "ms"];
  const whole = Math.floor(ms / size);
  const left = Math.floor((ms % size) / smaller);
  const text = `${whole} ${name}${name === "day" && whole !== 1 ? "s" : ""}`;
  return left ? `${text} ${left} ${smallerName}` : text;
}

const clock = new Intl.DateTimeFormat("en-GB", {
  day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit", second: "2-digit",
});
const calendar = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "short", year: "numeric" });

export const dateTime = (ms: number) => clock.format(ms);
export const date = (ms: number) => calendar.format(ms);

/** How far from now, in the largest unit that fits: "3 h ago", "in 82 days". */
export function fromNow(ms: number, now: number): string {
  const away = Math.abs(ms - now);
  if (away < 60_000) return "just now";
  const [size, name] = away >= 86_400_000 ? [86_400_000, "day"] : away >= 3_600_000 ? [3_600_000, "hour"] : [60_000, "minute"];
  const text = plural(Math.floor(away / (size as number)), name as string);
  return ms < now ? `${text} ago` : `in ${text}`;
}
