"""The words that the record reader knows without a rule of the owner.

Tool names say which actions can have happened. A tool description can clarify the object, but
cannot turn another verb or an instruction into a report of success.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache

# A question mark, a quote and a comparison sign are not decoration.
MARKS = frozenset(".,;:!()[]*_#•✅✔☑🎉👍\ufe0f\ufeff")
PLAIN = frozenset(
    "a an the your our i we is are was were been has have of for to on in at with by from into via"
    " successfully id number reference ref confirmation".split()
)


_DENY = (
    "no not never neither nor none nothing nobody without unable fail failed fails failing failure refuse"
    " refused decline declined reject rejected reverse reversed undone instead except almost nearly barely"
    " hardly mistake wrong false untrue stopped unfortunately however although though despite but dispute"
    " disputed lie cannot only partial partially partly incomplete missing skipped excluding"
)
_ATTEMPT = (
    "tried try trying attempt attempts attempted retry retries retried retrying timeout timeouts timed error"
    " errors errored resent reissued resubmitted again transient"
)
# A condition, a wish or a plan takes back what stands beside it: "refunded, if it was approved".
_CONDITION = (
    "if unless once when whenever until provided assuming whether should could would may might can maybe"
    " perhaps possibly probably likely pending being eligible able"
)
_PLAN = (
    "will shall going want wish like please soon shortly later tomorrow expect expected hope plan need"
    " needs needed must recommend suggest consider advise ensure"
)
_EARLIER = "already earlier previously before beforehand ago last yesterday since originally prior previous initially"
_HEARSAY = "said says wrote told mentioned asked asks claims claimed according colleague heard reported reports"
DOUBT = frozenset(" ".join((_DENY, _ATTEMPT, _CONDITION, _PLAN, _EARLIER, _HEARSAY)).split())


_IRREGULAR = {
    "sent": "send", "paid": "pay", "made": "make", "wrote": "write", "written": "write", "took": "take",
    "taken": "take", "gave": "give", "given": "give", "sold": "sell", "bought": "buy", "built": "build",
    "held": "hold", "kept": "keep", "ran": "run", "began": "begin", "begun": "begin", "chose": "choose",
    "chosen": "choose", "withdrew": "withdraw", "withdrawn": "withdraw", "drew": "draw", "drawn": "draw",
}  # fmt: skip


def plain(word: str) -> str:
    return word.lower().replace("’", "'")


@lru_cache(maxsize=512)
def stem(word: str) -> str:
    """A word without its ending, so that "charged" and "charges" are the word in `create_charge`."""
    word = _IRREGULAR.get(word.lower(), word.lower())
    for ending in ("ing", "ed", "es", "s"):
        if word.endswith(ending) and len(word) - len(ending) >= 3 and not word.endswith("ss"):
            word = word[: -len(ending)]
            break
    if len(word) > 3 and word[-1] == word[-2] and word[-1] not in "aeious":
        word = word[:-1]  # submitted, logged, cancelled
    if len(word) > 3 and word[-1] in "ey":
        word = word[:-1] + ("" if word[-1] == "e" else "i")
    return word


_NAME_PART = re.compile(r"[A-Z]+(?![a-z])|[A-Za-z][a-z]*")
_FILLER = frozenset("api tool async sync".split())


def _described(text: str) -> list[str]:
    first = re.split(r"(?<=[.!?])\s", text.strip(), maxsplit=1)[0]
    words = [plain(word) for word in re.findall(r"[^\W\d_]+", first)]
    return [] if DOUBT & set(words) else [word for word in words if word not in PLAIN and len(word) > 2]


# A request to send is not a send, and a draft is not an email. Only the leading verb
# of the tool name describes the action. The last noun names its object.
_PAST = frozenset(
    "created added made issued generated opened filed logged recorded registered raised inserted scheduled"
    " booked reserved updated changed modified set adjusted edited marked revised amended sent emailed mailed"
    " notified delivered dispatched forwarded deleted removed erased cleared cancelled canceled closed started"
    " submitted written executed applied granted charged refunded transferred paid saved stored exported"
    " placed ordered posted moved assigned approved processed completed published uploaded".split()
)


@dataclass(frozen=True, slots=True)
class Action:
    verbs: frozenset[str]
    nouns: tuple[str, ...]

    def matches(self, verb: str, words: list[str]) -> bool:
        if verb not in self.verbs:
            return False
        if not self.nouns:
            return True
        at = words.index(verb)
        passive = any(x in {"was", "were", "is", "are", "been"} for x in words[:at])
        # "Created an order for a label" is not "created a label for an order".
        for word in words[:at] if passive else words[at + 1 :]:
            if word in {"a", "an", "the", "your", "our", "only", "exactly"}:
                continue
            if stem(word) == self.nouns[-1]:
                return True
            if stem(word) not in self.nouns:
                break
        return False


def action(tool: str, description: str) -> Action:
    name = [plain(x) for x in _NAME_PART.findall(tool) if plain(x) not in _FILLER]
    if not name:
        return Action(frozenset(), ())
    head = stem(name[0])
    verbs = {v for v in _PAST if stem(v) == head}
    nouns = name[1:]
    if not nouns:
        described = _described(description)
        if described and stem(described[0]) == head:
            nouns = described[1:]
    return Action(frozenset(verbs), tuple(stem(noun) for noun in nouns))


def completed(words: list[str]) -> str | None:
    """An active report or a passive one. A noun, an imperative and a quotation do not suffice."""
    verbs = [i for i, word in enumerate(words) if word in _PAST]
    if len(verbs) != 1:
        return None
    at = verbs[0]
    before = " ".join(words[:at])
    active = re.fullmatch(r"(?:(?:i|we)(?: have)? ?)?(?:successfully)?", before)
    passive = re.search(r"(?:^| )(?:was|were|is|are|has been|have been)(?: successfully)?$", before)
    if active or (passive and not set(words[:at]) & {"i", "we", "you", "he", "she", "they"}):
        return words[at]
    return None
