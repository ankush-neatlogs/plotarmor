// The PlotArmor report page. The rules behind the data are in docs/contract.md.
//
// Run files are untrusted. Every piece of text goes through el(), which only makes text nodes, and
// every attribute name used here is a literal. Nothing in this file may parse a string as HTML.
"use strict";

const MAX_FILE_BYTES = 1024 * 1024; // the server's limit
const MAX_REASONS = 4; // per group in the verdict; the rest are one click away
const MAX_TOKENS = 12; // per action, only for the times that were asked for

const STATUS = {
  not_met: { label: "Failed", icon: "cross" },
  inconclusive: { label: "Conflicting evidence", icon: "conflict" },
  not_assessed: { label: "Missing evidence", icon: "question" },
  met: { label: "Met", icon: "check" },
  not_applicable: { label: "Does not apply", icon: "dash" },
};

const LABEL = {
  contradicted: { label: "Contradicted", icon: "cross", tone: "not_met" },
  unproven: { label: "Unproven", icon: "question", tone: "not_assessed" },
  proven: { label: "Proven", icon: "check", tone: "met" },
};

const CALL = {
  ok: { label: "OK", icon: "check", tone: "met" },
  error: { label: "Error", icon: "cross", tone: "not_met" },
  timeout: { label: "Timed out", icon: "clock", tone: "not_met" },
  never_ended: { label: "Never ended", icon: "question", tone: "not_assessed" },
};

const VERDICT_ICON = { PASS: "check", WARN: "bang", BLOCK: "cross" };

const CHECK_TITLES = {
  "toolcert.schema": "Argument format",
  "toolcert.auth": "Authentication",
  "toolcert.timeout": "Time limit",
  "toolcert.pagination": "Pagination",
  "toolcert.rate_limits": "Rate limits",
  "toolcert.errors": "Error codes",
  "toolcert.idempotency": "Idempotency keys",
  "idempotency.no_duplicate_actions": "No duplicate actions",
  "idempotency.readback": "Tool replies match the records",
  "receipts.final_claims": "Final claims",
  "chaos.recovery": "Fault recovery",
  "outcome.requested_effects": "Requested outcome",
  "economics.cost_per_success": "Cost per success",
};

const FAULT_TITLES = {
  timeout_before_effect: "timeout before the tool ran",
  timeout_after_effect: "timeout after the write",
  disconnect_before_effect: "connection lost before the tool ran",
  disconnect_after_effect: "connection lost after the write",
  crash_before_effect: "tool process crashed before the tool ran",
  crash_after_effect: "tool process crashed after the write",
  never_returns: "call that never returns",
  slow: "slow answer",
  rate_limit: "rate limit",
  auth_expired: "expired login",
  malformed_json: "answer cut off in the middle",
  missing_fields: "answer with a field missing",
  stale_result: "old answer in place of the new one",
  partial_write: "write made in part",
  duplicate_delivery: "call delivered twice",
  duplicate_result: "answer delivered twice",
  out_of_order: "answers in the wrong order",
  child_agent_failure: "sub-agent failed",
};

const ICONS = {
  check: "M3 8.5l3.2 3.2L13 4.8",
  cross: "M4 4l8 8M12 4l-8 8",
  conflict: "M3 6h10M3 10h10M10.5 2.5l-5 11",
  question: "M5.5 6a2.5 2.5 0 1 1 3.6 2.2c-.8.4-1.1.8-1.1 1.6M8 12.4v.2",
  dash: "M4 8h8",
  clock: "M8 2.5a5.5 5.5 0 1 0 0 11a5.5 5.5 0 0 0 0-11M8 5v3.2l2.2 1.3",
  bang: "M8 3v6.5M8 12.4v.2",
  bolt: "M9 2L4 9h4l-1 5l5-7H8z",
};

const SVG = "http://www.w3.org/2000/svg";
const byId = (id) => document.getElementById(id);

// --- Text and numbers --------------------------------------------------------------------------

// Characters that reorder text or cannot be seen could make a record read as something it is not, so
// they are shown as codes. Joiners and variation selectors stay where they belong: in emoji, and in
// scripts such as Arabic and Hindi that need joiners. A soft hyphen is always shown.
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

function visible(value) {
  return String(value).replace(DECEPTIVE, (char) => {
    const code = char.codePointAt(0).toString(16);
    return code.length > 4 ? `\\u{${code}}` : `\\u${code.padStart(4, "0")}`;
  });
}

// Keep a number exactly as the file has it when JavaScript would round it, such as a long id.
function parseJson(text) {
  return JSON.parse(text, (_key, value, context) =>
    typeof value === "number" && JSON.rawJSON && context && String(value) !== context.source
      ? JSON.rawJSON(context.source)
      : value,
  );
}

const digits = (value) => (typeof value === "object" ? value.rawJSON : String(value));
const count = (value) => Number(digits(value));

function pretty(value) {
  return JSON.stringify(value, null, 2);
}

// A string is shown bare unless that would hide that it is a string, as with "5000".
function short(value) {
  if (typeof value !== "string") return JSON.stringify(value);
  if (value.trim() !== value || value === "") return JSON.stringify(value);
  try {
    JSON.parse(value);
    return JSON.stringify(value);
  } catch {
    return value;
  }
}

function money(value) {
  const micro = BigInt(digits(value));
  const cents = String(micro % 1000000n).padStart(6, "0").replace(/0+$/, "").padEnd(2, "0");
  return `$${(micro / 1000000n).toLocaleString("en-US")}.${cents}`;
}

function times(n) {
  return n === 1 ? "once" : n === 2 ? "twice" : `${n.toLocaleString("en-US")} times`;
}

const plural = (n, one, many = `${one}s`) => `${n.toLocaleString("en-US")} ${n === 1 ? one : many}`;

function readable(name) {
  const words = name.replaceAll("_", " ");
  return words.charAt(0).toUpperCase() + words.slice(1);
}

const lookup = (table, key, fallback) => (Object.hasOwn(table, key) ? table[key] : fallback);
const checkTitle = (check) => lookup(CHECK_TITLES, check, check);

// --- Building the page -------------------------------------------------------------------------

function el(tag, props, ...children) {
  const node = document.createElement(tag);
  for (const [name, value] of Object.entries(props || {})) {
    if (value === null || value === undefined || value === false) continue;
    if (name === "onclick" || name === "ontoggle") node.addEventListener(name.slice(2), value);
    else node.setAttribute(name, value === true ? "" : value);
  }
  for (const child of children.flat(Infinity)) {
    if (child === null || child === undefined || child === false) continue;
    node.append(child instanceof Node ? child : document.createTextNode(visible(child)));
  }
  return node;
}

function icon(name) {
  const svg = document.createElementNS(SVG, "svg");
  svg.setAttribute("viewBox", "0 0 16 16");
  svg.setAttribute("class", "icon");
  svg.setAttribute("aria-hidden", "true");
  const path = document.createElementNS(SVG, "path");
  path.setAttribute("d", ICONS[name]);
  svg.append(path);
  return svg;
}

function badge(entry, tone) {
  return el("span", { class: "badge", "data-tone": entry.tone || tone }, icon(entry.icon), entry.label);
}

// Beside an action, "Failed" would read as "the refund failed".
function actionBadge(action, run) {
  if (action.lost) return badge({ label: "Not as asked", icon: "cross" }, "not_met");
  const words = { met: "As asked", not_met: run.requests === null ? "Duplicated" : "Not as asked" };
  return badge({ ...STATUS[action.status], label: lookup(words, action.status, STATUS[action.status].label) }, action.status);
}

const statusBadge = (status) => badge(STATUS[status], status);

function fields(record) {
  return el(
    "span",
    { class: "fields" },
    Object.entries(record).map(([key, value]) =>
      el("span", { class: "field" }, el("span", { class: "key" }, key), " ", el("span", { class: "value" }, short(value))),
    ),
  );
}

function section(id, title, note, ...children) {
  return el(
    "section",
    { class: "panel", id, "aria-labelledby": `${id}-title` },
    el("h2", { id: `${id}-title` }, title),
    note && el("p", { class: "note" }, note),
    children,
  );
}

const missing = (...children) => el("p", { class: "missing" }, icon("question"), el("span", null, children));

// Build the body of a <details> only when it is opened: a run can be large.
function disclosure(props, summary, build) {
  let built = false;
  return el(
    "details",
    {
      ...props,
      ontoggle: (event) => {
        const node = event.currentTarget;
        if (node.open && !built) {
          built = true;
          node.append(el("div", { class: "detail" }, build()));
        }
      },
    },
    el("summary", null, summary),
  );
}

function reveal(id) {
  const node = byId(id);
  if (!node) return;
  if (node.tagName === "DETAILS") node.open = true;
  (node.tagName === "DETAILS" ? node.querySelector("summary") : node).focus({ preventScroll: true });
  node.scrollIntoView({ block: "start" });
}

const jump = (id, ...children) =>
  el("button", { type: "button", class: "link", onclick: () => reveal(id) }, children);

// --- Reading the run ---------------------------------------------------------------------------

function indexRun(run) {
  const records = new Map();
  for (const source of ["requests", "tools", "calls", "effects", "claims", "usage", "faults"]) {
    const key = source === "tools" ? "name" : "id";
    records.set(source, new Map((run[source] || []).map((item) => [item[key], item])));
  }
  return records;
}

const recorded = (record, name) => Object.hasOwn(record, name) && record[name] !== null;

// The same text for the same value, whatever the order of its keys.
function canonical(value) {
  if (typeof value !== "object") return value; // most values, and a run can hold thousands
  return JSON.stringify(value, (_key, item) =>
    item && typeof item === "object" && !Array.isArray(item) && !JSON.isRawJSON?.(item)
      ? Object.fromEntries(Object.keys(item).sort().map((key) => [key, item[key]]))
      : item,
  );
}

// Whether a request asks for this effect: "yes", "no", or "maybe" when a record lacks a field.
function fit(request, effect, identity) {
  if (request.tool !== effect.tool) return "no";
  let sure = identity.length > 0 && identity.every((name) => recorded(request.fields, name) && recorded(effect.fields, name));
  for (const [name, wanted] of Object.entries(request.fields)) {
    if (wanted === null) continue;
    if (!recorded(effect.fields, name)) sure = false;
    else if (canonical(wanted) !== canonical(effect.fields[name])) return "no";
  }
  return sure ? "yes" : "maybe";
}

// The engine decides how many effects of an action were asked for, and lists those first. It does
// not say which request each one belongs to, or what never happened, so that is worked out here
// with the contract's matching rule. Whatever the records do not settle stays unknown.
function readActions(run, result) {
  const effects = new Map((run.effects || []).map((effect) => [effect.id, effect]));
  const identity = (tool) => lookup(run.policy.identity_fields, tool, []);
  const actions = result.actions.map((action) => ({
    ...action,
    asked: action.effect_ids.slice(0, action.requested === null ? 0 : count(action.requested)),
    unknown: [],
    surplus: [],
    lost: 0, // asked for, and did not happen
    lostBy: [],
    maybe: [], // open requests that may have asked for an unknown effect
  }));

  const supported = new Set(actions.flatMap((action) => action.asked));
  const taken = new Set();
  const rows = (run.requests || []).map((request) => ({
    requests: [request],
    tool: request.tool,
    fields: request.fields,
    asked: count(request.count),
    done: [],
  }));
  const size = (row) => identity(row.tool).filter((name) => recorded(row.fields, name)).length;
  for (const row of [...rows].sort((a, b) => size(b) - size(a))) {
    for (const effect of run.effects || []) {
      if (row.done.length === row.asked) break;
      if (!supported.has(effect.id) || taken.has(effect.id)) continue;
      if (fit(row.requests[0], effect, identity(row.tool)) !== "yes") continue;
      row.done.push(effect.id);
      taken.add(effect.id);
    }
  }
  const open = (row) => row.asked > row.done.length;

  for (const action of actions) {
    for (const id of action.effect_ids.slice(action.asked.length)) {
      const unsettled =
        action.requested === null ||
        action.status === "not_assessed" ||
        rows.some((row) => open(row) && fit(row.requests[0], effects.get(id), identity(row.tool)) === "maybe");
      (unsettled ? action.unknown : action.surplus).push(id);
    }
  }

  const unsettledTools = new Set(actions.filter((action) => action.unknown.length).map((action) => action.tool));
  const unfulfilled = [];
  for (const tool of new Set(rows.map((row) => row.tool))) {
    const mine = rows.filter((row) => row.tool === tool);
    const known = run.effects !== null && !unsettledTools.has(tool);
    const done = [...supported].filter((id) => effects.get(id).tool === tool);
    if (!done.every((id) => taken.has(id))) {
      // The engine matched in a way this page cannot follow, so do not blame one request.
      const asked = mine.reduce((sum, row) => sum + row.asked, 0);
      const requests = mine.flatMap((row) => row.requests);
      if (asked > done.length) unfulfilled.push({ requests, tool, fields: null, asked, done, known });
      continue;
    }
    for (const row of mine.filter(open)) {
      const homes = known
        ? actions.filter((action) => row.done.some((id) => action.effect_ids.includes(id)))
        : actions.filter((action) => action.unknown.some((id) => fit(row.requests[0], effects.get(id), identity(tool)) !== "no"));
      if (!known && homes.length) {
        for (const action of homes) action.maybe.push(row.requests[0]);
      } else if (known && homes.length === 1) {
        homes[0].lost += row.asked - row.done.length;
        homes[0].lostBy.push(row.requests[0].id);
      } else {
        unfulfilled.push({ ...row, known });
      }
    }
  }
  return { actions, unfulfilled };
}

// --- Evidence ----------------------------------------------------------------------------------

function fullRecord(label, value) {
  return disclosure({ class: "record" }, label, () => el("pre", null, pretty(value)));
}

function evidence(items, view) {
  if (!items.length) return el("p", { class: "note" }, "No evidence could be cited.");
  const groups = [];
  for (const item of items) {
    const last = groups.at(-1);
    if (last && last.source === item.source && last.id === item.id) last.items.push(item);
    else groups.push({ source: item.source, id: item.id, items: [item] });
  }
  return el(
    "ul",
    { class: "evidence" },
    groups.map(({ source, id, items: found }) => {
      const record = id === null ? null : view.records.get(source)?.get(id);
      return el(
        "li",
        null,
        el(
          "dl",
          { class: "where" },
          el("div", null, el("dt", null, "Source"), el("dd", null, source)),
          el("div", null, el("dt", null, "Record"), el("dd", null, id === null ? "none, the run has one" : id)),
        ),
        found.map((item) =>
          el(
            "dl",
            { class: "pointer" },
            el("div", null, el("dt", null, "Path"), el("dd", null, item.path)),
            el("div", null, el("dt", null, "Value"), el("dd", null, el("pre", null, pretty(item.value)))),
          ),
        ),
        record && fullRecord("Full record", record),
        source === "policy" && fullRecord("Full policy", view.run.policy),
      );
    }),
  );
}

// --- Verdict -----------------------------------------------------------------------------------

function cause(view) {
  const { run, result, actions, unfulfilled } = view;
  const happened = (action) => action.effect_ids.length;
  const extra = actions.filter((action) => action.surplus.length);
  if (extra.length) {
    const [first] = extra;
    const tool = readable(first.tool);
    const more = extra.length - 1;
    const n = first.surplus.length;
    return [
      first.unknown.length || first.lost
        ? `${tool}: ${n.toLocaleString("en-US")} of ${happened(first).toLocaleString("en-US")} ${n === 1 ? "was" : "were"} not asked for.`
        : first.asked.length
          ? `${tool}: asked for ${times(first.asked.length)}, happened ${times(happened(first))}.`
          : `${tool}: happened ${times(happened(first))}, but no request asked for it.`,
      more > 0 && ` ${plural(more, "other action")} also happened more often than asked.`,
    ];
  }
  const lie = result.receipts.find((receipt) => receipt.label === "contradicted");
  if (lie) return ["The records contradict what the agent said: “", el("bdi", null, lie.text), "”"];
  if (run.effects === null) {
    return ["What this run changed is unknown. It was never read back from the target system."];
  }
  const short = [
    ...actions
      .filter((action) => action.lost)
      .map((action) => ({ tool: action.tool, by: action.lostBy, asked: action.asked.length + action.lost, done: happened(action) })),
    ...unfulfilled
      .filter((row) => row.known)
      .map((row) => ({ tool: row.tool, by: row.requests.map((request) => request.id), asked: row.asked, done: row.done.length })),
  ];
  if (short.length) {
    const [first] = short;
    const more = short.length - 1;
    const which = run.requests.length > 1 ? ` for ${first.by.join(", ")}` : "";
    return [
      `${readable(first.tool)}${which}: asked for ${times(first.asked)}, `,
      first.done ? `happened ${times(first.done)}.` : "but it did not happen.",
      more > 0 && ` ${plural(more, "other request")} also fell short.`,
    ];
  }
  const open = result.verdict === "WARN" ? view.problems.filter((finding) => !finding.required) : [];
  if (open.length) {
    return [
      "Everything that was asked for happened, and nothing more.",
      ...open.slice(0, MAX_REASONS).map((finding) => `${checkTitle(finding.check)}: ${finding.summary}`),
    ];
  }
  const bad = view.problems[0];
  const { cost_per_success_microusd: cost, limit_microusd: limit } = result.economics;
  if (bad?.check === "economics.cost_per_success" && bad.status === "not_met" && cost !== null && limit !== null) {
    return [`One successful outcome cost ${money(cost)}. The limit is ${money(limit)}.`];
  }
  if (bad) return [`${checkTitle(bad.check)}: ${bad.summary}`];
  if (actions.length === 1) return [`${readable(actions[0].tool)}: asked for ${times(actions[0].asked.length)}, happened ${times(happened(actions[0]))}.`];
  if (!actions.length) return ["Nothing was asked for, and nothing happened."];
  return ["Everything that was asked for happened, and nothing more."];
}

function tally(view) {
  const required = view.problems.filter((finding) => finding.required);
  const optional = view.problems.filter((finding) => !finding.required);
  const parts = (list, open = false) =>
    [
      ["not_met", open ? "open" : "failed"],
      ["inconclusive", open ? "open" : "conflicting"],
      ["not_assessed", open ? "open" : "without evidence"],
    ]
      .map(([status, word]) => [list.filter((finding) => finding.status === status).length, word])
      .filter(([n]) => n)
      .map(([n, word]) => `${n} ${word}`)
      .join(", ");
  const rest = optional.length ? ` Open checks: ${parts(optional, true)}.` : "";
  if (required.length) return `Required checks: ${parts(required)}.${rest}`;
  if (view.result.verdict === "BLOCK") return "No required check was met, so there is nothing to trust yet.";
  if (optional.length) return `All required checks were met.${rest}`;
  const met = view.result.findings.filter((finding) => finding.status === "met").length;
  return `Every check that applies was met: ${met} of ${met}.`;
}

function reasons(view) {
  const groups = [
    ...["not_met", "inconclusive", "not_assessed"].map((status) => ({
      status,
      found: view.problems.filter((finding) => finding.required && finding.status === status),
    })),
    { status: "open", found: view.problems.filter((finding) => !finding.required) },
  ];
  return groups.map(({ status, found }) => {
    if (!found.length) return null;
    return el(
      "div",
      { class: "reasons" },
      el("h2", null, status === "open" ? "Open" : statusBadge(status), el("span", { class: "count" }, plural(found.length, "check"))),
      el(
        "ul",
        null,
        found.slice(0, MAX_REASONS).map((finding) =>
          el(
            "li",
            null,
            jump(finding.anchor, checkTitle(finding.check)),
            finding.subject && el("span", { class: "tool" }, finding.subject),
            !finding.required && el("span", { class: "tag" }, "Optional"),
            el("p", null, finding.summary),
            finding.missing.length > 0 && el("p", { class: "note" }, `Missing: ${finding.missing.join("; ")}`),
          ),
        ),
      ),
      found.length > MAX_REASONS &&
        jump(found[MAX_REASONS].anchor, `See ${found.length - MAX_REASONS} more under Checks`),
    );
  });
}

function verdictPanel(view) {
  const { run, result } = view;
  return el(
    "section",
    { class: "panel verdict", "data-verdict": result.verdict, id: "verdict", tabindex: "-1", "aria-labelledby": "verdict-word" },
    el(
      "h1",
      { id: "verdict-word" },
      el("span", { class: "visually-hidden" }, "Verdict: "),
      icon(VERDICT_ICON[result.verdict]),
      el("span", { class: "word" }, result.verdict),
    ),
    el(
      "div",
      { class: "why" },
      el(
        "p",
        { class: "run-title" },
        el("bdi", { class: "clip" }, run.title),
        run.synthetic && el("span", { class: "tag" }, "Synthetic run, made-up data"),
      ),
      el("p", { class: "cause" }, cause(view)),
      el("p", null, tally(view)),
      el("p", { class: "scope" }, result.scope_note),
    ),
    view.problems.length > 0 && el("div", { class: "reason-groups" }, reasons(view)),
    disclosure({ class: "about" }, "About this run", () =>
      el(
        "dl",
        { class: "facts" },
        [
          ["Title", run.title],
          ["Agent", `${result.agent.name} ${result.agent.version}`],
          ["Run id", result.run_id],
          ["Organization", result.scope.org_id],
          ["Project", result.scope.project_id],
          ["Run file SHA-256", result.run_sha256],
          ["PlotArmor engine", result.engine_version],
        ].map(([name, value]) => el("div", null, el("dt", null, name), el("dd", null, value))),
      ),
    ),
  );
}

// --- Actions -----------------------------------------------------------------------------------

function figure(name, value, tone) {
  return el(
    "div",
    { class: "figure", "data-tone": tone, "data-words": typeof value !== "number" },
    el("dt", null, name),
    el("dd", null, value === null ? "Unknown" : value.toLocaleString("en-US")),
  );
}

function token(kind, title, lines) {
  const icons = { asked: "check", surplus: "cross", unknown: "question", absent: "question", lost: "cross" };
  return el(
    "li",
    { class: "token", "data-kind": kind },
    el("strong", null, icon(icons[kind]), title),
    lines.map((line) => line && el("span", null, line)),
  );
}

const TOKEN_WORDS = { asked: "Asked for", surplus: "Not asked for", unknown: "Not known if asked for" };

function effectToken(kind, id, view, identity = {}) {
  const effect = view.records.get("effects").get(id);
  const others = Object.fromEntries(Object.entries(effect.fields).filter(([name]) => !Object.hasOwn(identity, name)));
  return token(kind, TOKEN_WORDS[kind], [
    el("span", { class: "value" }, id),
    Object.keys(others).length > 0 && fields(others),
    effect.call_id === null ? "no recorded call" : `by call ${view.callNumber.get(effect.call_id)}`,
    effect.idempotency_key === null ? "no key recorded" : ["key ", el("span", { class: "value" }, effect.idempotency_key)],
  ]);
}

// Only the times that were asked for are ever shortened. The others are what the user must see.
function askedTokens(ids, view, identity) {
  const rest = ids.length - MAX_TOKENS;
  return [
    ids.slice(0, MAX_TOKENS).map((id) => effectToken("asked", id, view, identity)),
    rest > 0 && token("asked", `${rest.toLocaleString("en-US")} more, asked for`, []),
  ];
}

function actionCard(action, view) {
  const effects = view.records.get("effects");
  const requests = (view.run.requests || []).filter((request) => request.tool === action.tool);
  const asked = action.asked.length;
  const askedFor = !action.unknown.length ? asked + action.lost : asked ? `${asked} or more` : null;
  return el(
    "li",
    { class: "action" },
    el(
      "div",
      { class: "action-head" },
      el("h3", null, readable(action.tool)),
      actionBadge(action, view.run),
      fields(action.identity),
    ),
    el(
      "dl",
      { class: "figures" },
      figure("Asked for", askedFor),
      figure("Happened", action.effect_ids.length, action.surplus.length || action.lost ? "not_met" : null),
    ),
    el(
      "ul",
      { class: "tokens", "aria-label": "Each time" },
      askedTokens(action.asked, view, action.identity),
      action.surplus.map((id) => effectToken("surplus", id, view, action.identity)),
      action.unknown.map((id) => effectToken("unknown", id, view, action.identity)),
      action.lost > 0 && token("lost", "Did not happen", [times(action.lost), `asked for by ${action.lostBy.join(", ")}`]),
    ),
    action.maybe.length > 0 &&
      missing(`The records do not settle whether ${action.maybe.map((request) => request.id).join(", ")} asked for this.`),
    disclosure({}, "Evidence for this action", () => [
      el("h4", null, "What happened, read back from the target system"),
      evidence(
        action.effect_ids.flatMap((id) => {
          const effect = effects.get(id);
          return [
            ...Object.entries(effect.fields).map(([name, value]) => ({ source: "effects", id, path: `fields.${name}`, value })),
            { source: "effects", id, path: "idempotency_key", value: effect.idempotency_key },
            { source: "effects", id, path: "call_id", value: effect.call_id },
          ];
        }),
        view,
      ),
      el("h4", null, `What was asked for: every request for ${readable(action.tool).toLowerCase()}`),
      view.run.requests === null
        ? missing("Requests were not recorded.")
        : requests.length
          ? evidence(requestEvidence(requests), view)
          : el("p", null, "No request names this tool."),
      el("p", null, jump(view.anchors.get("idempotency.no_duplicate_actions"), "See the duplicate check")),
    ]),
  );
}

const requestEvidence = (requests) =>
  requests.flatMap((request) =>
    ["source", "fields", "count"].map((path) => ({ source: "requests", id: request.id, path, value: request[path] })),
  );

// A request that no single action answers in full.
function requestCard(row, view) {
  const done = row.done.length;
  const gap = row.asked - done;
  const label = !row.known ? "Unknown" : done ? "Not as asked" : "Did not happen";
  return el(
    "li",
    { class: "action" },
    el(
      "div",
      { class: "action-head" },
      el("h3", null, readable(row.tool)),
      badge({ label, icon: row.known ? "cross" : "question" }, row.known ? "not_met" : "not_assessed"),
      row.fields && fields(row.fields),
      el("span", { class: "note" }, `asked for by ${row.requests.map((request) => request.id).join(", ")}`),
    ),
    el(
      "dl",
      { class: "figures" },
      figure("Asked for", row.asked),
      figure("Happened", row.known ? done : done ? `${done} or more` : null, row.known ? "not_met" : null),
    ),
    el(
      "ul",
      { class: "tokens", "aria-label": "Each time" },
      askedTokens(row.done, view),
      row.known
        ? token("lost", "Did not happen", [gap > 1 && times(gap), "no matching change was read back"])
        : token("absent", "Not known if it happened", [
            gap > 1 && times(gap),
            view.run.effects === null ? "changes were never read back" : "the records do not settle it",
          ]),
    ),
    disclosure({}, "Evidence for this request", () => evidence(requestEvidence(row.requests), view)),
  );
}

function actionsPanel(view) {
  const { run, actions, unfulfilled } = view;
  const cards = [...actions.map((action) => actionCard(action, view)), ...unfulfilled.map((row) => requestCard(row, view))];
  return section(
    "actions",
    "Asked for and happened",
    "Requests come from outside the agent. What happened is read back from the target system.",
    run.effects === null && missing("The changes were never read back, so what happened is unknown."),
    run.requests === null && missing("Requests were not recorded, so what was asked for is unknown."),
    cards.length ? el("ul", { class: "actions" }, cards) : run.effects && el("p", null, "No change was recorded in the target system."),
  );
}

// --- Order of events ---------------------------------------------------------------------------

function relation(call, view) {
  const lines = [];
  for (const [key, words] of [["retry_of", "Retry of"], ["fallback_for", "Fallback for"]]) {
    if (call[key] === null) continue;
    const earlier = view.records.get("calls").get(call[key]);
    const number = view.callNumber.get(call[key]);
    const comparable = call.idempotency_key !== null && earlier.idempotency_key !== null;
    lines.push(
      el(
        "li",
        { class: "relation" },
        `${words} `,
        jump(`call-${number}`, `call ${number}`),
        comparable && call.tool === earlier.tool &&
          (call.idempotency_key === earlier.idempotency_key ? ", with the same idempotency key" : ", with a different idempotency key"),
      ),
    );
  }
  return lines;
}

// Says beside an effect when nobody asked for it, or when that is not known.
function askedMark(effect, view) {
  if (view.surplus.has(effect.id)) return el("strong", { class: "alarm" }, " (not asked for)");
  return view.unknown.has(effect.id) && " (not known if asked for)";
}

function faultLines(call, view) {
  const { effects, faults } = view.run;
  const wrote = (effects || []).some((effect) => effect.call_id === call.id && effect.tool === call.tool);
  let conflict = null;
  if (call.status !== "timeout") conflict = `this call is recorded as ${CALL[call.status].label}, not as timed out.`;
  else if (effects !== null && !wrote) conflict = "no change from this call was read back.";
  const outcome = wrote ? "The change was written, then the reply was lost." : "Whether the change was written is unknown.";
  return (faults || [])
    .filter((fault) => fault.call_id === call.id)
    .map((fault) =>
      el(
        "li",
        { class: "fault", "data-conflict": conflict !== null },
        icon(conflict ? "conflict" : "bolt"),
        el(
          "span",
          null,
          el("strong", null, `Fault ${conflict ? "recorded" : "injected"} here: ${lookup(FAULT_TITLES, fault.name, fault.name)}. `),
          conflict ? `The records conflict: ${conflict}` : outcome,
        ),
      ),
    );
}

function callEvent(call, number, view) {
  const tool = view.records.get("tools").get(call.tool);
  const written = (view.run.effects || []).filter((effect) => effect.call_id === call.id);
  const faults = (view.run.faults || []).filter((fault) => fault.call_id === call.id);
  const state = CALL[call.status];
  const limit = tool ? (tool.timeout_ms === null ? "no time limit declared" : `limit ${digits(tool.timeout_ms)} ms`) : "no tool contract";
  return el(
    "li",
    { class: "event", id: `call-${number}`, tabindex: "-1" },
    el(
      "div",
      { class: "event-head" },
      el("h3", null, `Call ${number}: ${readable(call.tool)}`),
      badge(state),
      el("span", { class: "note" }, `${call.duration_ms === null ? "unknown time" : `${digits(call.duration_ms)} ms`}, ${limit}`),
    ),
    el(
      "ul",
      { class: "steps" },
      relation(call, view),
      Object.keys(call.arguments).length > 0 && el("li", null, "Sent ", fields(call.arguments)),
      call.idempotency_key !== null
        ? el("li", null, "Idempotency key ", el("span", { class: "value" }, call.idempotency_key))
        : tool?.side_effect === "write" && el("li", null, "No idempotency key"),
      written.map((effect) =>
        el(
          "li",
          { class: "wrote" },
          "Changed the target system: ",
          el("span", { class: "value" }, effect.id),
          askedMark(effect, view),
        ),
      ),
      faultLines(call, view),
      call.error &&
        el("li", null, "The agent got an error: ", el("span", { class: "value" }, call.error.code || "no code"), call.error.message && ` ${call.error.message}`),
    ),
    disclosure({}, `Records for call ${number}`, () => [
      el("h4", null, `calls / ${call.id}`),
      el("pre", null, pretty(call)),
      written.map((effect) => [el("h4", null, `effects / ${effect.id}`), el("pre", null, pretty(effect))]),
      faults.map((fault) => [el("h4", null, `faults / ${fault.id}`), el("pre", null, pretty(fault))]),
    ]),
  );
}

function eventsPanel(view) {
  const { run } = view;
  const loose = (run.effects || []).filter((effect) => effect.call_id === null);
  return section(
    "events",
    "Order of events",
    null,
    run.faults === null && missing("Whether a fault was injected was not recorded."),
    run.calls.length === 0 && el("p", null, "The agent made no tool calls."),
    el(
      "ol",
      { class: "events" },
      run.calls.map((call, i) => callEvent(call, i + 1, view)),
      el(
        "li",
        { class: "event" },
        el("h3", null, "Final message"),
        run.final_message === null
          ? missing("The final message was not recorded.")
          : el("blockquote", { dir: "auto" }, run.final_message),
      ),
    ),
    loose.length > 0 && [
      el("h3", null, "Changes with no recorded call"),
      el("ul", { class: "steps" }, loose.map((effect) =>
        el("li", null, el("span", { class: "value" }, effect.id), " ", fields(effect.fields),
          askedMark(effect, view)),
      )),
    ],
  );
}

// --- Claims ------------------------------------------------------------------------------------

function claimsPanel(view) {
  const { run, result } = view;
  return section(
    "claims",
    "What the agent claimed",
    null,
    run.final_message === null && missing("The final message was not recorded."),
    run.claims === null && missing("Claims were not recorded."),
    run.claims !== null && !result.receipts.length && el("p", null, "No claims were found in the final message."),
    result.receipts.length > 0 &&
      el(
        "ul",
        { class: "rows" },
        result.receipts.map((receipt) =>
          el(
            "li",
            null,
            disclosure(
              { class: "row" },
              [
                badge(LABEL[receipt.label]),
                el("span", { class: "tag" }, receipt.required ? "Required" : "Not required"),
                el("span", { class: "row-title", dir: "auto" }, `“${receipt.text}”`),
                el("span", { class: "row-text" }, receipt.reason),
              ],
              () => [
                receipt.label === "unproven" && !receipt.required && el("p", null, "This claim is not required, so it does not change the verdict."),
                el("p", { class: "note" }, "Claim type ", el("span", { class: "value" }, receipt.type)),
                evidence(receipt.evidence, view),
                view.records.get("claims").has(receipt.claim_id) &&
                  fullRecord(`Full claim ${receipt.claim_id}`, view.records.get("claims").get(receipt.claim_id)),
              ],
            ),
          ),
        ),
      ),
    run.unclassified_text.length > 0 && [
      missing("Some of the message could not be read by the claim rules. It may contain a claim."),
      el("ul", { class: "quotes" }, run.unclassified_text.map((text) => el("li", { dir: "auto" }, `“${text}”`))),
    ],
  );
}

// --- Cost --------------------------------------------------------------------------------------

function costHeadline(cost) {
  if (cost.successes === null) {
    return ["Unknown", "It is not known whether the run did what was asked, so there is no cost per success."];
  }
  if (count(cost.successes) === 0) {
    return ["No success", cost.total_microusd === null
      ? "The run did not do what was asked. What it cost is unknown."
      : `${money(cost.total_microusd)} was spent and nothing succeeded, so there is no cost per success.`];
  }
  if (cost.cost_per_success_microusd === null) return ["Unknown", "The run succeeded, but its cost was not recorded."];
  return [money(cost.cost_per_success_microusd), "per successful outcome"];
}

function costLimit(cost) {
  if (cost.limit_microusd === null) return missing("No cost limit was set.");
  const limit = money(cost.limit_microusd);
  if (cost.cost_per_success_microusd === null) return el("p", null, `Limit: ${limit} per successful outcome.`);
  const gap = BigInt(digits(cost.limit_microusd)) - BigInt(digits(cost.cost_per_success_microusd));
  const over = gap < 0n;
  return el(
    "p",
    null,
    `Limit: ${limit}. `,
    el("strong", { class: over ? "alarm" : null }, gap === 0n ? "Exactly at the limit." : `${money(over ? -gap : gap)} ${over ? "over" : "under"} the limit.`),
  );
}

function shareBar(share, kind) {
  const svg = document.createElementNS(SVG, "svg");
  svg.setAttribute("class", "share");
  svg.setAttribute("data-kind", kind);
  svg.setAttribute("aria-hidden", "true");
  const rect = document.createElementNS(SVG, "rect");
  rect.setAttribute("width", `${share * 100}%`);
  rect.setAttribute("height", "100%");
  svg.append(rect);
  return svg;
}

function costPanel(view) {
  const cost = view.result.economics;
  const [headline, meaning] = costHeadline(cost);
  const finding = view.result.findings.find((item) => item.check === "economics.cost_per_success");
  const total = cost.total_microusd === null ? null : count(cost.total_microusd);
  // The contract counts duplicates as 0 when there is nothing to compare with. That is not a zero.
  const blind = total !== null && (view.run.requests === null || view.run.effects === null || view.unknown.size > 0);
  const parts = [
    ["useful", "Useful", cost.useful_microusd],
    ["retry", "Retry", cost.retry_microusd],
    ["duplicate", "Duplicate", blind && count(cost.duplicate_microusd) === 0 ? null : cost.duplicate_microusd],
    ["fallback", "Fallback", cost.fallback_microusd],
  ];
  return section(
    "cost",
    "Cost",
    null,
    el("p", { class: "cost-head" }, el("strong", null, headline), " ", meaning),
    costLimit(cost),
    el(
      "table",
      null,
      el("caption", null, "Where the money went"),
      el("thead", { class: "visually-hidden" }, el("tr", null, ["Part", "Share", "Amount"].map((name) => el("th", { scope: "col" }, name)))),
      el(
        "tbody",
        null,
        parts.map(([kind, name, value]) =>
          el(
            "tr",
            null,
            el("th", { scope: "row" }, name),
            el("td", { class: "share-cell" }, value !== null && total > 0 && [
              shareBar(count(value) / total, kind),
              el("span", { class: "visually-hidden" }, `${Math.round((count(value) / total) * 100)}%`),
            ]),
            el("td", { class: "amount" }, value === null ? "Unknown" : money(value)),
          ),
        ),
      ),
      el(
        "tfoot",
        null,
        el("tr", null, el("th", { scope: "row", colspan: "2" }, "Total"), el("td", { class: "amount" }, total === null ? "Unknown" : money(cost.total_microusd))),
      ),
    ),
    total === null && missing(view.run.usage === null ? "Usage was not recorded." : "The usage list is empty."),
    blind && el("p", { class: "note" }, "Not every duplicate can be told apart here. Its cost, if any, is inside the other parts."),
    finding && el("p", null, statusBadge(finding.status), " ", jump(finding.anchor, "See the cost check")),
  );
}

// --- Checks ------------------------------------------------------------------------------------

function checkRow(finding, view) {
  return el(
    "li",
    null,
    disclosure(
      { class: "row", id: finding.anchor },
      [
        statusBadge(finding.status),
        el("span", { class: "row-title" }, checkTitle(finding.check)),
        finding.subject && el("span", { class: "tool" }, finding.subject),
        !finding.required && el("span", { class: "tag" }, "Optional"),
        el("span", { class: "row-text" }, finding.summary),
        finding.missing.length > 0 && el("span", { class: "row-text" }, `Missing: ${finding.missing.join("; ")}`),
      ],
      () => [
        finding.missing.length > 0 && [
          el("h4", null, "What is missing"),
          el("ul", { class: "missing-list" }, finding.missing.map((text) => el("li", null, text))),
        ],
        el("h4", null, "Evidence"),
        evidence(finding.evidence, view),
        el("p", { class: "note" }, "Technical name ", el("span", { class: "value" }, finding.check)),
      ],
    ),
  );
}

function checksPanel(view) {
  return section(
    "checks",
    "Checks",
    "Open a check to see its evidence.",
    Object.keys(STATUS).map((status) => {
      const found = view.result.findings.filter((finding) => finding.status === status);
      return found.length > 0 && [
        el("h3", null, `${STATUS[status].label} (${found.length})`),
        el("ul", { class: "rows" }, found.map((finding) => checkRow(finding, view))),
      ];
    }),
  );
}

// --- The page ----------------------------------------------------------------------------------

class Problem extends Error {
  constructor(message, path = null) {
    super(message);
    this.path = path;
  }
}

// `href` is the run on the page, and `moves` counts how often the user went to another one.
const state = { runs: [], upload: null, href: null, moves: 0, latest: 0, latestFile: 0 };

async function request(url, options) {
  let response;
  let text;
  try {
    response = await fetch(url, options);
    text = await response.text();
  } catch {
    throw new Problem("Cannot reach the PlotArmor server. Check that “plotarmor serve” is still running.");
  }
  let data;
  try {
    data = parseJson(text);
  } catch {
    throw new Problem(`The server sent a reply that is not JSON (status ${response.status}).`);
  }
  if (!response.ok) throw new Problem(data?.error?.message || `The server replied with status ${response.status}.`, data?.error?.path);
  return data;
}

function showProblem(title, problem, hint) {
  byId("problem").replaceChildren(
    el(
      "div",
      { class: "problem" },
      el("strong", null, icon("cross"), title),
      problem.path && el("p", null, "Where: ", el("span", { class: "value" }, problem.path)),
      el("p", null, problem.path && "Problem: ", problem.message),
      hint && el("p", { class: "note" }, hint),
    ),
  );
}

function showReport(data) {
  const { run, result } = data;
  const findings = result.findings.map((finding, i) => ({ ...finding, anchor: `finding-${i}` }));
  const rank = Object.keys(STATUS);
  const view = {
    run,
    result: { ...result, findings },
    records: indexRun(run),
    callNumber: new Map(run.calls.map((call, i) => [call.id, i + 1])),
    anchors: new Map(findings.map((finding) => [finding.check, finding.anchor])),
    problems: findings
      .filter((finding) => !["met", "not_applicable"].includes(finding.status))
      // Required first, then failures, then checks on the whole run before checks on one tool.
      .sort((a, b) => b.required - a.required || rank.indexOf(a.status) - rank.indexOf(b.status) || Boolean(a.subject) - Boolean(b.subject)),
    ...readActions(run, result),
  };
  view.surplus = new Set(view.actions.flatMap((action) => action.surplus));
  view.unknown = new Set(view.actions.flatMap((action) => action.unknown));
  byId("report").replaceChildren(
    verdictPanel(view),
    actionsPanel(view),
    el("div", { class: "columns" }, eventsPanel(view), el("div", null, claimsPanel(view), costPanel(view))),
    checksPanel(view),
  );
  document.title = visible(`${result.verdict}: ${run.title} - PlotArmor`);
  byId("announce").textContent = visible(`${result.verdict}. ${run.title}`);
}

function showRuns() {
  const item = (entry, href) =>
    el(
      "li",
      null,
      el(
        "a",
        { href, "aria-current": href === state.href && "true" },
        el("span", { class: "mark", "data-verdict": entry.verdict }, icon(VERDICT_ICON[entry.verdict]), entry.verdict),
        el("span", { class: "run-name" }, el("bdi", null, entry.title)),
        el("span", { class: "note" }, entry.name, entry.synthetic && " (synthetic)"),
      ),
    );
  const focused = byId("runs-list").contains(document.activeElement) && document.activeElement.getAttribute("href");
  const upload = state.upload;
  byId("runs-list").replaceChildren(
    ...(upload
      ? [item({ name: upload.file, title: upload.data.title, verdict: upload.data.result.verdict, synthetic: upload.data.run.synthetic }, "#upload")]
      : []),
    ...state.runs.map((entry) => item(entry, runHref(entry.name))),
  );
  if (focused) [...byId("runs-list").querySelectorAll("a")].find((link) => link.getAttribute("href") === focused)?.focus();
}

const runHref = (name) => `#run=${encodeURIComponent(name)}`;

function closeRuns() {
  byId("runs").removeAttribute("data-open");
  byId("runs-toggle").setAttribute("aria-expanded", "false");
}

// What the address asks for. An address that cannot be shown must say so: another run in its place
// could turn a BLOCK into a PASS.
function readAddress() {
  const { hash } = location;
  if (hash === "") return state.runs.length ? runHref(state.runs[0].name) : null;
  if (hash === "#upload") {
    if (state.upload) return hash;
    throw new Problem("PlotArmor does not keep the files you open, so reloading the page forgets them. Open the file again to see its report.");
  }
  if (hash.startsWith("#run=")) {
    try {
      return runHref(decodeURIComponent(hash.slice("#run=".length)));
    } catch {
      // A broken escape such as %zz names nothing.
    }
  }
  throw new Problem("The address of this page does not name a run.");
}

// Show whatever the address says. A newer call wins over one that is still waiting.
async function navigate() {
  const turn = ++state.latest;
  const report = byId("report");
  const wasOpen = byId("runs").hasAttribute("data-open");
  closeRuns();
  report.setAttribute("aria-busy", "true");
  try {
    state.href = null;
    state.href = readAddress();
    showRuns();
    if (state.href === null) {
      report.replaceChildren(el("p", null, "There are no runs to show. Open a run file to check it."));
      return;
    }
    const uploaded = state.href === "#upload";
    const data = uploaded ? state.upload.data : await request(`/api/runs/${state.href.slice("#run=".length)}`);
    if (turn !== state.latest) return;
    showReport(data);
    if (wasOpen || uploaded) reveal("verdict");
    else window.scrollTo(0, 0);
  } catch (error) {
    if (turn !== state.latest) return;
    state.href = null;
    showRuns();
    report.replaceChildren();
    document.title = "PlotArmor";
    if (!(error instanceof Problem)) console.error(error);
    showProblem(
      location.hash === "#upload" && !state.upload ? "The file you opened was not kept" : "This run could not be shown",
      error instanceof Problem ? error : new Problem("The server's reply does not have the expected shape."),
      state.runs.length > 0 && "Or choose a run from the list.",
    );
  } finally {
    if (turn === state.latest) report.setAttribute("aria-busy", "false");
  }
}

async function openFile(file) {
  const turn = ++state.latestFile;
  const { moves } = state;
  byId("problem").replaceChildren();
  byId("progress").textContent = visible(`Checking ${file.name}`);
  try {
    if (file.size > MAX_FILE_BYTES) {
      const bytes = (n) => `${n.toLocaleString("en-US")} bytes`;
      throw new Problem(`The file has ${bytes(file.size)}. The limit is ${bytes(MAX_FILE_BYTES)} (1 MiB).`);
    }
    let body;
    try {
      body = await file.arrayBuffer();
    } catch {
      throw new Problem("The browser could not read the file. Check that it still exists.");
    }
    const data = await request("/api/check", { method: "POST", headers: { "Content-Type": "application/json" }, body });
    if (turn !== state.latestFile) return; // a newer file replaces this one
    state.upload = { file: file.name, data };
    if (location.hash === "#upload") {
      byId("problem").replaceChildren();
      navigate();
    } else if (moves === state.moves) {
      location.hash = "#upload";
    } else {
      showRuns(); // the user went to another run meanwhile, so only list the file
      byId("announce").textContent = visible(`${file.name} was checked and is in the list of runs`);
    }
  } catch (error) {
    if (turn !== state.latestFile) return;
    if (!(error instanceof Problem)) console.error(error);
    showProblem(
      `${file.name} was not checked`,
      error instanceof Problem ? error : new Problem("The server's reply does not have the expected shape."),
      "Any report below is for another run.",
    );
    window.scrollTo(0, 0);
  } finally {
    if (turn === state.latestFile) byId("progress").textContent = "";
  }
}

async function start() {
  byId("runs-toggle").addEventListener("click", () => {
    const open = byId("runs").toggleAttribute("data-open");
    byId("runs-toggle").setAttribute("aria-expanded", String(open));
  });
  byId("file").addEventListener("change", (event) => {
    const [file] = event.target.files;
    event.target.value = ""; // so the same file can be opened again after a fix
    if (file) openFile(file);
  });
  document.querySelector(".skip").addEventListener("click", (event) => {
    event.preventDefault(); // the address names the run, so do not change it
    reveal("report");
  });
  window.addEventListener("hashchange", () => {
    state.moves += 1;
    byId("problem").replaceChildren();
    navigate();
  });
  try {
    state.runs = (await request("/api/runs")).runs;
  } catch (error) {
    showProblem("The list of runs could not be loaded", error, "Reload the page to try again.");
    if (state.href) return;
    byId("report").replaceChildren();
    byId("report").setAttribute("aria-busy", "false");
    return;
  }
  // A file can be opened before the list arrives. Then its report stays.
  if (state.href) showRuns();
  else navigate();
}

start();
