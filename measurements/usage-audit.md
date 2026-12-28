# Saved benchmark costs, 29 December 2026 (BENCH-094)

**Billing remains unresolved. Do not start paid calls.** The five ledgers below agree with the token counts in the saved responses. They do not prove the amount billed. They predate durable reservations. They store neither request IDs nor a record of each dispatch.

| Run | Responses | List-price debits, USD | Response cost fields, USD |
|---|---:|---:|---:|
| ACID, DeepSeek 1214, full run | 5,278 | 5.74297425 | 0.700755621 |
| ACID, DeepSeek 1214, setup | 36 | 0.05341575 | 0.008614854 |
| ACID, Haiku, setup only | 41 | 0.04269830 | 0.042698300 |
| ACID, Qwen, setup only | 55 | 0.09839286 | 0.028103964 |
| tau2, DeepSeek 1214, baseline | 6,272 | 4.87549560 | 0.753360408 |
| tau2, DeepSeek 1214, original Shield and declarations 2 | 6,296 | 5.16042465 | 0.763322871 |
| Five ledgers | 17,978 | 15.97340141 | 2.296856018 |

The two DeepSeek ACID groups share a ledger. The split uses saved usage. The tau2 groups include the customer model. Their combined list-price debit is $10.03592025. Separate ledgers do not enforce a shared cap. Do not infer available credit from these amounts.

For each ledger, the check compares every recomputed price and its multiplicity, not only the total. It rounds to one trillionth of a dollar to remove binary float noise. The response IDs are distinct. A match does not exclude an unrecorded request or prove which equal-price debit belongs to which response. The provider cost fields differ from list prices. Only provider records can establish final charges.

## Unresolved items

- A separate ACID setup ledger contains four HTTP 404 responses without usage. Keep the full $0.01978260 debit. Do not assume a refund.
- SafeRetry has 30,107 distinct OpenRouter responses including setup. It retains token counts but no corresponding debit ledger or final charge evidence. The two empty Gemini files do not establish a cost.
- SafeRetry Luna has 2,022 response entries including setup. Its ledger contains 2,028 debits totaling $0.12929150 at list prices. The response entries have no usable IDs. The six-entry difference remains unexplained. Do not retry Luna.
- No local file proves whether a prior process stopped between dispatch and a ledger entry. Treat historical open reservations as unknown, not zero. Keep the hold until an authorized provider export resolves these gaps and independent review passes.

## Repeat the offline check

Run this from the local artifact directory that contains `acid-bench`, `acid-bench-smoke`, `tau2` and `saferetry`. Use Python without optimization so it checks assertions. The command does not contact a provider or modify any file.

```sh
python3 - <<'PY'
import json
from collections import Counter
from decimal import Decimal
from pathlib import Path

def read(path):
    return json.loads(path.read_text(), parse_float=Decimal)

def lines(path):
    return [json.loads(s, parse_float=Decimal) for s in path.read_text().splitlines()]

def acid(short):
    for path in Path("acid-bench/runs").glob(short + "*/*/r*/logs/*/*/tool-calling*.json"):
        for row in read(path):
            for r in row["info"]["agent_usage_records"]:
                yield r["response_id"], r["response_model"], r["usage"]

def tau(arm):
    for path in Path("tau2/runs/live/simulations").glob("*-" + arm + "/results.json"):
        for run in read(path)["simulations"]:
            for message in run["messages"]:
                r = message.get("raw_data")
                if r:
                    yield r["id"], r["model"], r["usage"]

ids = set()
def unique(rid):
    assert rid and rid not in ids
    ids.add(rid)

def money(usd):
    return Decimal(usd).quantize(Decimal("1e-12"))

def check(responses, ledger, model, input_price, output_price, count):
    charges = Counter()
    costs = Decimal(0)
    for rid, served, usage in responses:
        unique(rid)
        assert served == model
        cost = usage["prompt_tokens"] * Decimal(input_price) + usage["completion_tokens"] * Decimal(output_price)
        charges[money(cost / 1_000_000)] += 1
        costs += usage["cost"]
    debits = lines(Path(ledger))
    assert len(debits) == count and all(d["known"] is True for d in debits)
    assert charges == Counter(money(d["usd"]) for d in debits)
    print(ledger, count, sum(map(money, (d["usd"] for d in debits))), costs)

ds = "deepseek/deepseek-v4.1-flash-1214"
for short, model, price_in, price_out, n in (
    ("deepseek-1214", ds, "0.15", "0.60", 5314),
    ("haiku", "anthropic/claude-haiku-5.5", "0.10", "0.50", 41),
    ("qwen", "qwen/qwen3.8-flash", "0.15", "0.47", 55),
):
    check(acid(short), f"acid-bench/runs/{short}.ledger.jsonl", model, price_in, price_out, n)
for arm, suffix, n in (("raw", "", 6272), ("guard-v2", "-guard", 6296)):
    check(tau(arm), f"tau2/runs/live/ledgers{suffix}/deepseek-1214.jsonl", ds, "0.15", "0.60", n)

smoke = lines(Path("acid-bench-smoke/runs/deepseek-1214.ledger.jsonl"))
assert len(smoke) == 4 and all(not d["known"] and d["note"] == "HTTP 404" for d in smoke)
print("Unknown:", sum(money(d["usd"]) for d in smoke))
base = Path("saferetry/runs")
calls = Counter()
for path in base.glob("*.jsonl"):
    if path.name == "luna-spent.jsonl":
        continue
    for row in lines(path):
        for r in row["served"]:
            assert r["model"] == row["model"]
            calls[r["model"]] += 1
            if r["model"] != "gpt-6-luna":
                unique(r["id"])
luna = lines(base / "luna-spent.jsonl")
print("SafeRetry:", calls, "Luna ledger:", len(luna), sum(money(d["usd"]) for d in luna))
assert len(ids) == 48085
print("Incomplete billing evidence. Do not spend.")
PY
```
