# Design of the web app

PlotArmor is an instrument for reading evidence. People come to it with a doubt, often in a hurry. It answers in one sentence, shows what the sentence rests on, and says plainly what it does not know.

## Where things are

| Question | Page | First thing on it |
|---|---|---|
| What does it do, in one look? | **Demo** `/demo`, only after `plotarmor demo` | The same request three times, side by side: one refund or two |
| Can I release this version? What is running? | **Agents** `/` | One sentence about all agents, then one line for each: newest test, certificate, production |
| Why did it pass, or not? What changed since? | **Result** `/results/$id`, `/certificates/$id` | The verdict, then its cause, how long it holds, and what changed in production |
| May I release it, in half a minute? | **Result** of `plotarmor assess` | The verdict and one sentence for each of six areas, word for word as on the command line, each with a small picture and the way to its evidence |
| Is this claim true for each tool, fault or repeat? | **Claim** `/results/$id/$claim` | Every check, measured value beside limit, with its evidence |
| Which run was it? | **Runs** `/runs` | Filters that live in the address, and pages |
| What happened? Did it do this twice? | **Run** `/runs/$id` | One sentence, then the timeline |

Every page has the same order: verdict, cause, evidence. A piece of evidence is a link to the exact record, which opens and takes the focus.

## The line

One idea carries the design: a line that goes on, stops or breaks.

- **A call** is a line from the agent, past PlotArmor, to the tool and back. PlotArmor is a gate across it. A stopped call turns around at the gate and never reaches the tool. A lost reply is a break in the line.
- **Attempts at the same write** stand side by side on the same rows, with what went wrong between them. A record in the target system is a solid block, so one block or two is seen before a word is read. On a narrow screen the attempts follow each other.
- **A version** is a line from its test to its certificate to production. It is solid only where the next step is about the same version.
- **A certificate** is a line from issue to expiry, and it ends where the certificate was taken back.

This is the only bold thing here. Everything around it stays quiet: no gradients, shadows, charts or motion.

## Marks

| Means | Looks like |
|---|---|
| It is there | Solid |
| It did not happen | An empty box with a dotted edge, and the words |
| Nobody knows | **Hatched**, with a dashed edge and a question mark. Never a zero, a blank or a check mark |
| Good, bad, care | A shape, a word, and then a color. "Certified" is only for a certificate that was verified just now. A warning says "Not certified" |
| A count | One small block for each thing, as many as were counted. What went wrong is red and taller |
| Broken on purpose | Violet, used for injected faults only, so nobody takes a test for an accident |

A value that the app does not know, because the service is newer, is shown by its name with the mark for "nobody knows".

## Type and color

- **Atkinson Hyperlegible Next and Mono.** They were drawn so that 0 and O, or 1, l and I, cannot be confused. That matters when the text is an id or a hash. Mono is for values from the records only, so data and our own words never look alike.
- **Blue-black ink on pale green-grey.** The ink of registers and the paper of chart recorders. Ink is the main color of the app, so the status colors are the only strong ones. Dark mode turns the same roles around.
- Colors are named by role in `src/styles.css`. All text has a contrast of at least 4.5 to 1, checked by axe in both themes.

## Words

Short, plain English. "Taken back", not "revoked". "Only watched", not "observe mode". An error says what happened and what to do. Text from a run is shown as it is, as text only, and characters that are invisible or change its direction appear as codes.
