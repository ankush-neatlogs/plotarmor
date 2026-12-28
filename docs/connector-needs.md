# What a connector to a trace platform needs

General requirements for the Neatlogs connector and for any similar platform. It describes needs only, not how a platform works inside.

## Reading traces

**Access**
- Read-only use of one project. The key comes from the environment and is never logged or stored.
- The project comes from the key. If the user also names one and they differ, stop.
- Off until the user turns it on. Bounded sizes, a time limit, no redirects to another host.
- A saved trace file works in place of the network, so every test runs without a service.

**From each trace**
- A stable trace id. One trace becomes one run.
- The agent's name and its release or commit. If there is none, the owner supplies a version. The version of the tracing library is not the version of the agent.
- For each tool call: id, name, arguments, result, status, error type, start and end, and the id that the model gave the call.
- For each model turn: the model and its token counts, and which tool calls it asked for.
- The final message that the user received.

**Rules**
- An unknown token count or cost stays unknown. Some interfaces return zero for it: such a zero is unknown.
- A clipped value is not a whole value. Clipping can happen in the tracing library, in storage and in the API. Look for all three, including a marker inside the text.
- A redacted value cannot identify an action: two customers can share one placeholder.
- A trace can say that a tool call was replayed or simulated. The tool then did not run. Never treat it as a production call.
- A call that hung or crashed may be missing from the trace.
- The last output in a trace is not always the final message. If it equals a tool result, the message is missing.
- A conversation is not a piece of work. Never use a session id as `task_id`.
- Traces show neither what was asked for nor the effects in the target system. Both are `not_assessed` until the owner supplies them.
- A trace that is still being written is not imported.

## Sending results back

- Off by default. The user chooses the project.
- Send the verdict, the state of each check, the ids of the trace and its steps, the hash of the assessment and a link. No arguments, results, message text or personal data.
- A key made from the assessment id, so that sending again creates no second entry, also after days. A changed assessment is a new revision.
- After a lost answer, send the same content with the same key.
- A platform that knows only pass and fail cannot hold our result. Send `not_assessed` and `inconclusive` as incomplete, together with our own word. WARN is never sent as a pass.
- A BLOCK is a failure only if a check is `not_met`. A BLOCK for missing evidence is incomplete.
- Send repeated trials one by one, not as a majority or an average.
- Cost for each success is not cost for each run. Send it under its own name.

## Faults and the Shield in someone else's sandbox

- One place through which every tool call passes, with the tool's name, its input and a way to run the real tool.
- Faults are a layer over live, replayed or simulated answers, not another kind of answer.
- "The write happened, but the answer was lost" needs a tool with real state. A replayed answer has none.
- The sandbox reports which faults were applied. A planned fault that was not applied makes the trial invalid, never passed.
- No faults in production, and no real external system.
