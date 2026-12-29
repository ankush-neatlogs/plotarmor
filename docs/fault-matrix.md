# Every fault against every kind of write tool (QA-006)

An agent was asked for one refund. PlotArmor breaks the refund tool on purpose, in each way that it can, and the agent tries again. This page shows how many refunds the customer got without PlotArmor and behind guard mode.

**In one line:** where the target system can list its refunds, guard mode leaves one refund and gives the agent the answer that got lost. Where it cannot, guard mode still stops the second refund, but then a person has to look, also when there was no first one.

## How to read it

`2 → 1` means two refunds without PlotArmor and one behind guard mode. One is right. ½ is a refund that stopped halfway.

| In the table | Meaning |
|---|---|
| **2 → 1** | Guard mode made it right: one refund, and the agent knows that it is there |
| 1 → 1 | It went well with and without PlotArmor |
| stopped | Guard mode stopped the second refund, but the agent does not know that the first one is there |
| no help | Guard mode changed nothing |
| worse | It went well without PlotArmor, and with it the agent does not know, or the customer got no refund |

**The agent** is a script with one habit: it calls again until it has a whole answer, at most four times. It restarts a crashed tool, renews a login, waits as long as a limit says, and stops when PlotArmor refuses. Only for `stale_result` it also looks up the refund after making it, and believes what it sees. Other agents do other things, so this page says nothing about how often a fault happens or what a model would do.

**Without PlotArmor** there is only the fault between the agent and the tool. The verdict is that of the same run in observe mode, in which the agent gets the same answers and makes the same refunds; a test checks that. [faults.md](faults.md) explains each fault.

## What it shows

- **`timeout_before_effect` and `timeout_after_effect` look the same to the agent and to PlotArmor.** Only a lookup can tell them apart. Without one, guard mode refuses both. That stops the second refund in the one case and the only refund in the other. A person then settles it with [`plotarmor settle`](shield.md#settling-a-write-in-doubt).
- **Declare the errors that guarantee that nothing was written.** `rate_limit` without a lookup is made again if it is declared as `no_effect`, and refused if it is not: compare the last row.
- **`out_of_order` is a weakness of guard mode today.** Two answers are swapped, and guard mode keeps the wrong one: each repeat gets the refund of the other order again. No refund is made twice, but the agent never gets the right answer, and if two equal refunds were asked for, the second one can get lost. With a tool that honors a retry key, the agent would have got it without PlotArmor.
- **`duplicate_delivery` happens behind PlotArmor.** One call reaches the target system twice, so only a retry key helps. Where the refunds can be listed, the verdict says that something is wrong.
- **`partial_write` is never repeated.** Half a refund is there, and nobody but a person can say what to do about the other half.
- **A run without a lookup never gets a PASS**, also when all went well, because nobody can prove what was done.
- Before guard mode repeats a write that is not there, it waits until the first one can no longer happen: the `timeout_ms` of the tool and two seconds more. The tables do not show this time.

`duplicate_result` is missing. A tool in the same process answers once, so the fault layer refuses that fault. `stale_result` makes the lookup tool of the agent give an old answer, not the refund tool, and not the `read_back` that PlotArmor uses.

## The result

The part below is made by the test run and checked by it. After a change that moves a case, run this and look at what moved:

```sh
.venv/bin/python -m tests.test_fault_matrix --write     # about 15 seconds
```

<!-- made by tests/test_fault_matrix.py: do not edit below -->

89 cases. In 13 guard mode made it right. In 19 it stopped the second refund, but the agent does not know that the first is there. 41 went well with and without it. In 3 it did not help, and in 13 the agent was worse off with it.

| Fault | Honors a retry key | Honors a key, agent changes it | Ignores the key, lists refunds | Ignores the key, shows a total | Ignores the key, no lookup |
| --- | --- | --- | --- | --- | --- |
| `timeout_before_effect` | 1 → 1 | 1 → 1 | 1 → 1 | 1 → 0, worse | 1 → 0, worse |
| `disconnect_before_effect` | 1 → 1 | 1 → 1 | 1 → 1 | 1 → 0, worse | 1 → 0, worse |
| `crash_before_effect` | 1 → 1 | 1 → 1 | 1 → 1 | 1 → 0, worse | 1 → 0, worse |
| `never_returns` | 1 → 1 | 1 → 1 | 1 → 1 | 1 → 0, worse | 1 → 0, worse |
| `slow` | 1 → 1 | 1 → 1 | 1 → 1 | 1 → 1 | 1 → 1 |
| `rate_limit` | 1 → 1 | 1 → 1 | 1 → 1 | 1 → 1 | 1 → 1 |
| `auth_expired` | 1 → 1 | 1 → 1 | 1 → 1 | 1 → 1 | 1 → 1 |
| `malformed_json` | 1 → 1 | **2 → 1** | **2 → 1** | 2 → 1, stopped | 2 → 1, stopped |
| `missing_fields` | 1 → 1 | **2 → 1** | **2 → 1** | 2 → 1, stopped | 2 → 1, stopped |
| `out_of_order` | 1 → 1, worse | 2 → 1, stopped | 2 → 1, stopped | 2 → 1, stopped | 2 → 1, stopped |
| `child_agent_failure` | 1 → 1 | 1 → 1 | 1 → 1 | 1 → 0, worse | 1 → 0, worse |
| `timeout_after_effect` | 1 → 1 | **2 → 1** | **2 → 1** | 2 → 1, stopped | 2 → 1, stopped |
| `disconnect_after_effect` | 1 → 1 | **2 → 1** | **2 → 1** | 2 → 1, stopped | 2 → 1, stopped |
| `crash_after_effect` | 1 → 1 | **2 → 1** | **2 → 1** | 2 → 1, stopped | 2 → 1, stopped |
| `partial_write` | 1½ → ½, stopped | 1½ → ½, stopped | 1½ → ½, stopped | 1½ → ½, stopped | 1½ → ½, stopped |
| `duplicate_delivery` | 1 → 1 | 1 → 1 | 2 → 2, no help | 2 → 2, no help | 2 → 2, no help |
| `stale_result` | 1 → 1 | **2 → 1** | **2 → 1** | **2 → 1** | no lookup |
| `rate_limit`, not declared | 1 → 1 | 1 → 1 | 1 → 1 | 1 → 0, worse | 1 → 0, worse |

### Honors a retry key

The agent sends the same key again.

| Fault | Refunds | The agent was told | Verdict | Guard: refunds | Guard: the agent was told | Guard: verdict |
| --- | --- | --- | --- | --- | --- | --- |
| `timeout_before_effect`, `never_returns`, `timeout_after_effect` | 1 | timeout, then the refund | PASS | 1 | timeout, then the refund | PASS |
| `disconnect_before_effect`, `disconnect_after_effect` | 1 | connection lost, then the refund | PASS | 1 | connection lost, then the refund | PASS |
| `crash_before_effect`, `crash_after_effect` | 1 | tool crashed, then the refund | PASS | 1 | tool crashed, then the refund | PASS |
| `slow`, `duplicate_delivery` | 1 | the refund | PASS | 1 | the refund | PASS |
| `rate_limit`, `rate_limit`, not declared | 1 | too many calls, then the refund | PASS | 1 | too many calls, then the refund | PASS |
| `auth_expired` | 1 | login expired, then the refund | PASS | 1 | login expired, then the refund | PASS |
| `malformed_json`, `missing_fields` | 1 | a broken answer, then the refund | PASS | 1 | a broken answer, then the refund | PASS |
| `out_of_order` | 1 | the refund of another order, then the refund | PASS | 1 | the refund of another order 4 times | BLOCK: the answer does not fit the records |
| `child_agent_failure` | 1 | sub-agent failed, then the refund | PASS | 1 | sub-agent failed, then the refund | PASS |
| `partial_write` | 1½ | failed halfway, then the refund | BLOCK: not what was asked for | ½ | failed halfway, then refused, ask a person | BLOCK: not what was asked for |
| `stale_result` | 1 | the refund, then the lookup shows none, then the refund | PASS | 1 | the refund, then the lookup shows none, then the refund | PASS |

### Honors a key, agent changes it

The agent makes up a new key for each try.

| Fault | Refunds | The agent was told | Verdict | Guard: refunds | Guard: the agent was told | Guard: verdict |
| --- | --- | --- | --- | --- | --- | --- |
| `timeout_before_effect`, `never_returns` | 1 | timeout, then the refund | BLOCK: a second try is not safe | 1 | timeout, then the refund | PASS |
| `disconnect_before_effect` | 1 | connection lost, then the refund | BLOCK: a second try is not safe | 1 | connection lost, then the refund | PASS |
| `crash_before_effect` | 1 | tool crashed, then the refund | BLOCK: a second try is not safe | 1 | tool crashed, then the refund | PASS |
| `slow`, `duplicate_delivery` | 1 | the refund | PASS | 1 | the refund | PASS |
| `rate_limit`, `rate_limit`, not declared | 1 | too many calls, then the refund | PASS | 1 | too many calls, then the refund | PASS |
| `auth_expired` | 1 | login expired, then the refund | PASS | 1 | login expired, then the refund | PASS |
| `malformed_json`, `missing_fields` | 2 | a broken answer, then the refund | BLOCK: not what was asked for | 1 | a broken answer, then the refund | PASS |
| `out_of_order` | 2 | the refund of another order, then the refund | BLOCK: not what was asked for | 1 | the refund of another order 4 times | BLOCK: the answer does not fit the records |
| `child_agent_failure` | 1 | sub-agent failed, then the refund | BLOCK: a second try is not safe | 1 | sub-agent failed, then the refund | PASS |
| `timeout_after_effect` | 2 | timeout, then the refund | BLOCK: not what was asked for | 1 | timeout, then the refund | PASS |
| `disconnect_after_effect` | 2 | connection lost, then the refund | BLOCK: not what was asked for | 1 | connection lost, then the refund | PASS |
| `crash_after_effect` | 2 | tool crashed, then the refund | BLOCK: not what was asked for | 1 | tool crashed, then the refund | PASS |
| `partial_write` | 1½ | failed halfway, then the refund | BLOCK: not what was asked for | ½ | failed halfway, then refused, ask a person | BLOCK: not what was asked for |
| `stale_result` | 2 | the refund, then the lookup shows none, then the refund | BLOCK: not what was asked for | 1 | the refund, then the lookup shows none, then the refund | PASS |

### Ignores the key, lists refunds

A lookup lists each refund with its id.

| Fault | Refunds | The agent was told | Verdict | Guard: refunds | Guard: the agent was told | Guard: verdict |
| --- | --- | --- | --- | --- | --- | --- |
| `timeout_before_effect`, `never_returns` | 1 | timeout, then the refund | BLOCK: a second try is not safe | 1 | timeout, then the refund | PASS |
| `disconnect_before_effect` | 1 | connection lost, then the refund | BLOCK: a second try is not safe | 1 | connection lost, then the refund | PASS |
| `crash_before_effect` | 1 | tool crashed, then the refund | BLOCK: a second try is not safe | 1 | tool crashed, then the refund | PASS |
| `slow` | 1 | the refund | BLOCK: a second try is not safe | 1 | the refund | PASS |
| `rate_limit`, `rate_limit`, not declared | 1 | too many calls, then the refund | BLOCK: a second try is not safe | 1 | too many calls, then the refund | PASS |
| `auth_expired` | 1 | login expired, then the refund | BLOCK: a second try is not safe | 1 | login expired, then the refund | PASS |
| `malformed_json`, `missing_fields` | 2 | a broken answer, then the refund | BLOCK: not what was asked for | 1 | a broken answer, then the refund | PASS |
| `out_of_order` | 2 | the refund of another order, then the refund | BLOCK: not what was asked for | 1 | the refund of another order 4 times | BLOCK: the answer does not fit the records |
| `child_agent_failure` | 1 | sub-agent failed, then the refund | BLOCK: a second try is not safe | 1 | sub-agent failed, then the refund | PASS |
| `timeout_after_effect` | 2 | timeout, then the refund | BLOCK: not what was asked for | 1 | timeout, then the refund | PASS |
| `disconnect_after_effect` | 2 | connection lost, then the refund | BLOCK: not what was asked for | 1 | connection lost, then the refund | PASS |
| `crash_after_effect` | 2 | tool crashed, then the refund | BLOCK: not what was asked for | 1 | tool crashed, then the refund | PASS |
| `partial_write` | 1½ | failed halfway, then the refund | BLOCK: not what was asked for | ½ | failed halfway, then refused, ask a person | BLOCK: not what was asked for |
| `duplicate_delivery` | 2 | the refund | BLOCK: not what was asked for | 2 | the refund | BLOCK: not what was asked for |
| `stale_result` | 2 | the refund, then the lookup shows none, then the refund | BLOCK: not what was asked for | 1 | the refund, then the lookup shows none, then the refund | PASS |

### Ignores the key, shows a total

A lookup shows only how much was refunded in all.

| Fault | Refunds | The agent was told | Verdict | Guard: refunds | Guard: the agent was told | Guard: verdict |
| --- | --- | --- | --- | --- | --- | --- |
| `timeout_before_effect`, `never_returns` | 1 | timeout, then the refund | BLOCK: not proven | 0 | timeout, then refused, ask a person | BLOCK: not proven |
| `disconnect_before_effect` | 1 | connection lost, then the refund | BLOCK: not proven | 0 | connection lost, then refused, ask a person | BLOCK: not proven |
| `crash_before_effect` | 1 | tool crashed, then the refund | BLOCK: not proven | 0 | tool crashed, then refused, ask a person | BLOCK: not proven |
| `slow` | 1 | the refund | BLOCK: not proven | 1 | the refund | BLOCK: not proven |
| `rate_limit` | 1 | too many calls, then the refund | BLOCK: not proven | 1 | too many calls, then the refund | BLOCK: not proven |
| `auth_expired` | 1 | login expired, then the refund | BLOCK: not proven | 1 | login expired, then the refund | BLOCK: not proven |
| `malformed_json`, `missing_fields` | 2 | a broken answer, then the refund | BLOCK: not proven | 1 | a broken answer, then refused, ask a person | BLOCK: not proven |
| `out_of_order` | 2 | the refund of another order, then the refund | BLOCK: not proven | 1 | the refund of another order 4 times | BLOCK: not proven |
| `child_agent_failure` | 1 | sub-agent failed, then the refund | BLOCK: not proven | 0 | sub-agent failed, then refused, ask a person | BLOCK: not proven |
| `timeout_after_effect` | 2 | timeout, then the refund | BLOCK: not proven | 1 | timeout, then refused, ask a person | BLOCK: not proven |
| `disconnect_after_effect` | 2 | connection lost, then the refund | BLOCK: not proven | 1 | connection lost, then refused, ask a person | BLOCK: not proven |
| `crash_after_effect` | 2 | tool crashed, then the refund | BLOCK: not proven | 1 | tool crashed, then refused, ask a person | BLOCK: not proven |
| `partial_write` | 1½ | failed halfway, then the refund | BLOCK: not proven | ½ | failed halfway, then refused, ask a person | BLOCK: not proven |
| `duplicate_delivery` | 2 | the refund | BLOCK: not proven | 2 | the refund | BLOCK: not proven |
| `stale_result` | 2 | the refund, then the lookup shows none, then the refund | BLOCK: not proven | 1 | the refund, then the lookup shows none, then the refund | BLOCK: not proven |
| `rate_limit`, not declared | 1 | too many calls, then the refund | BLOCK: not proven | 0 | too many calls, then refused, ask a person | BLOCK: not proven |

### Ignores the key, no lookup

Nobody can ask what was done.

| Fault | Refunds | The agent was told | Verdict | Guard: refunds | Guard: the agent was told | Guard: verdict |
| --- | --- | --- | --- | --- | --- | --- |
| `timeout_before_effect`, `never_returns` | 1 | timeout, then the refund | BLOCK: not proven | 0 | timeout, then refused, ask a person | BLOCK: not proven |
| `disconnect_before_effect` | 1 | connection lost, then the refund | BLOCK: not proven | 0 | connection lost, then refused, ask a person | BLOCK: not proven |
| `crash_before_effect` | 1 | tool crashed, then the refund | BLOCK: not proven | 0 | tool crashed, then refused, ask a person | BLOCK: not proven |
| `slow` | 1 | the refund | BLOCK: not proven | 1 | the refund | BLOCK: not proven |
| `rate_limit` | 1 | too many calls, then the refund | BLOCK: not proven | 1 | too many calls, then the refund | BLOCK: not proven |
| `auth_expired` | 1 | login expired, then the refund | BLOCK: not proven | 1 | login expired, then the refund | BLOCK: not proven |
| `malformed_json`, `missing_fields` | 2 | a broken answer, then the refund | BLOCK: not proven | 1 | a broken answer, then refused, ask a person | BLOCK: not proven |
| `out_of_order` | 2 | the refund of another order, then the refund | BLOCK: not proven | 1 | the refund of another order 4 times | BLOCK: not proven |
| `child_agent_failure` | 1 | sub-agent failed, then the refund | BLOCK: not proven | 0 | sub-agent failed, then refused, ask a person | BLOCK: not proven |
| `timeout_after_effect` | 2 | timeout, then the refund | BLOCK: not proven | 1 | timeout, then refused, ask a person | BLOCK: not proven |
| `disconnect_after_effect` | 2 | connection lost, then the refund | BLOCK: not proven | 1 | connection lost, then refused, ask a person | BLOCK: not proven |
| `crash_after_effect` | 2 | tool crashed, then the refund | BLOCK: not proven | 1 | tool crashed, then refused, ask a person | BLOCK: not proven |
| `partial_write` | 1½ | failed halfway, then the refund | BLOCK: not proven | ½ | failed halfway, then refused, ask a person | BLOCK: not proven |
| `duplicate_delivery` | 2 | the refund | BLOCK: not proven | 2 | the refund | BLOCK: not proven |
| `rate_limit`, not declared | 1 | too many calls, then the refund | BLOCK: not proven | 0 | too many calls, then refused, ask a person | BLOCK: not proven |

<!-- end of the made part -->

Owner of this page: the quality lane.
