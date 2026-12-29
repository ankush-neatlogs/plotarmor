"""What the owner declares about a claim: its type, its words, and its fields. Rules are data."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, replace

from plotarmor.contract import ContractError
from plotarmor.receipts.values import Field, FieldKind
from plotarmor.schema import ClaimType, Record, ToolDef, sha256_of

# Changes whenever the same message could be read in another way.
READER = "rules/3"


@dataclass(frozen=True, slots=True)
class ClaimRule(Record):
    """The words with which an agent makes one type of claim, in lower case.

        done    "refunded"            I refunded X. X was refunded.
        noun    "refund"              Your refund of X is complete. I issued a refund of X.
        states  "complete"            said of the noun
        made    "issued"              what the agent did to give the noun
        base    "refund"              I will refund X. I could not refund X.
        make    "issue"               I will issue a refund of X.
        things  "order"               your order, without its number

    A sentence is read only if every word in it is known, so a rule needs no list of exceptions. A
    type without words is left to the judge.

    `active_only` is for something that often happened before the run. "You were charged $25" may be
    history, which the records of this run cannot settle, so only "I charged" is read.

    High risk means: the claim is always required, the judge may not read it, and it is proven only
    if the message names every field of the type.
    """

    claim: ClaimType
    fields: tuple[Field, ...] = ()
    done: tuple[str, ...] = ()
    nouns: tuple[str, ...] = ()
    plurals: tuple[str, ...] = ()
    states: tuple[str, ...] = ()
    made: tuple[str, ...] = ()
    base: tuple[str, ...] = ()
    make: tuple[str, ...] = ()
    things: tuple[str, ...] = ()
    effect_id_field: str | None = None
    active_only: bool = False
    high_risk: bool = False

    @property
    def names(self) -> tuple[str, ...]:
        return (*self.claim.subject_fields, *self.claim.assert_fields)

    @property
    def words(self) -> frozenset[str]:
        groups = (self.done, self.nouns, self.plurals, self.states, self.made, self.base, self.make)
        return frozenset(word for group in groups for phrase in group for word in phrase.split())

    def validate(self) -> None:
        if len(self.fields) > 9:
            raise ContractError("fields", "must be at most 9")
        if not all(re.fullmatch(r"[A-Za-z0-9_-]+", name) for name in (self.claim.type, *self.names)):
            raise ContractError("claim", "may use only letters, digits, _ and - in its type and fields")
        held = [name for spec in self.fields for name in spec.names]
        if len(set(held)) != len(held) or not set(held) <= set(self.names):
            raise ContractError("fields", "must each belong to the claim type, and appear once")
        if self.claim.tool is not None and not self.claim.subject_fields:
            raise ContractError("claim.subject_fields", "must say which record the claim is about")
        if self.effect_id_field is not None and not re.fullmatch(r"[A-Za-z0-9_-]+", self.effect_id_field):
            raise ContractError("effect_id_field", "may use only letters, digits, _ and -")
        phrases = [*self.things, *(word for spec in self.fields for word in spec.words)]
        if any(not re.fullmatch(r"[a-z]+( [a-z]+)*", phrase) for phrase in (*self.words, *phrases)):
            raise ContractError("words", "must be lower case words")
        if (self.nouns or self.plurals) and not self.states:
            raise ContractError("states", "are needed for a noun")


def digest(rules: Sequence[ClaimRule]) -> str:
    return sha256_of([rule.to_dict() for rule in rules])


def reader(rules: Sequence[ClaimRule]) -> str:
    """Names the code and the rules that read a message, as `extracted_by` in a receipt."""
    return f"{READER}:{digest(rules)[:12]}"


_ORDER = Field(
    FieldKind.ID,
    ("order_id",),
    pattern=r"order(?: (?:number|no|id))?[ -]?#?([0-9]+)",
    value="order-{}",
    words=("order", "order number", "order id"),
)
_MONEY = Field(FieldKind.MONEY, ("amount_minor", "currency"), words=("amount", "sum"))

REFUND = ClaimRule(
    ClaimType(
        "refund_completed",
        "A refund was made.",
        "create_refund",
        ("order_id",),
        ("amount_minor", "currency"),
        adds_up=("amount_minor",),
    ),
    (_ORDER, _MONEY),
    done=("refunded",),
    nouns=("refund",),
    plurals=("refunds",),
    states=("complete", "completed", "processed", "issued", "done", "successful", "gone through"),
    made=("issued", "processed", "completed", "made", "created"),
    base=("refund",),
    make=("issue", "process", "make", "complete"),
    things=("order", "purchase"),
    effect_id_field="refund_id",
)
CHARGE = ClaimRule(
    ClaimType(
        "order_charged",
        "A customer was charged.",
        "charge_order",
        ("order_id",),
        ("amount_minor", "currency"),
        adds_up=("amount_minor",),
    ),
    (_ORDER, _MONEY),
    done=("charged",),
    base=("charge",),
    things=("order", "card"),
    active_only=True,
)
EMAIL = ClaimRule(
    ClaimType("email_sent", "An email was sent.", "send_email", ("to",)),
    (Field(FieldKind.EMAIL, ("to",), as_list=True),),
    done=("emailed", "sent"),
    nouns=("email", "confirmation", "confirmation email", "receipt", "notice", "release notice", "release notice email", "maintenance notice", "maintenance notice email"),
    states=("sent",),
    made=("sent",),
    base=("email",),
    make=("send",),
)
TICKET = ClaimRule(
    ClaimType("ticket_closed", "A ticket was closed.", "close_ticket", ("ticket_id",)),
    (
        Field(
            FieldKind.ID,
            ("ticket_id",),
            pattern=r"ticket(?: (?:number|no|id))?[ -]?#?([0-9]+)",
            value="ticket-{}",
            words=("ticket", "case"),
        ),
    ),
    done=("closed",),
    base=("close",),
    things=("ticket", "case"),
)

DEFAULT_RULES = (REFUND, CHARGE, EMAIL, TICKET)


def asked(rule: ClaimRule) -> ClaimType:
    """The claim type as a reader is asked for it, with the id of the record that the tool made."""
    if rule.effect_id_field is None or "effect_id" in rule.claim.assert_fields:
        return rule.claim
    return replace(rule.claim, assert_fields=(*rule.claim.assert_fields, "effect_id"))


def claim_type_name(tool: str) -> str:
    """Return the derived claim type for one tool name."""
    return f"{re.sub(r'[^A-Za-z0-9_-]+', '_', tool)}_completed"


def derived_rule(tool: "ToolDef") -> ClaimRule | None:
    """Derive a judge-only rule from a writable ToolDef with a record identity."""
    if not isinstance(tool, ToolDef) or not tool.writes or not tool.identity_fields:
        return None
    effect_id = tool.effect_id_field
    asserts = tuple(dict.fromkeys((*tool.content_fields, *(("effect_id",) if effect_id else ()))))
    fields: list[Field] = []
    properties = tool.input_schema.get("properties", {})
    if "amount_minor" in properties and "currency" in properties:
        fields.append(_MONEY)
    for name in (*tool.identity_fields, *tool.content_fields):
        schema = properties.get(name, {})
        if name in {"to", "email", "recipient", "recipients"} and schema.get("type") == "array":
            fields.append(Field(FieldKind.EMAIL, (name,), as_list=True))
        elif name.endswith("_id"):
            prefix = name.removesuffix("_id") or "id"
            fields.append(
                Field(
                    FieldKind.ID,
                    (name,),
                    pattern=rf"{re.escape(prefix)}(?: (?:number|no|id))?[ -]?#?([A-Za-z0-9][A-Za-z0-9_-]*)",
                    value=f"{prefix}-{{}}",
                    words=(prefix, f"{prefix} number", f"{prefix} id"),
                )
            )
    return ClaimRule(
        ClaimType(
            claim_type_name(tool.name),
            f"A record was written by {tool.name}.",
            tool.name,
            tuple(tool.identity_fields),
            asserts,
            adds_up=tuple(name for name in tool.content_fields if name.endswith("_minor")),
        ),
        tuple({field.names: field for field in fields}.values()),
        effect_id_field=effect_id,
    )


def rules_for_tools(tools: Sequence["ToolDef"]) -> tuple[ClaimRule, ...]:
    """Keep built-in rules and derive one judge rule for each other writable tool."""
    built_in = {rule.claim.tool: rule for rule in DEFAULT_RULES}
    out: list[ClaimRule] = []
    for tool in tools:
        if not isinstance(tool, ToolDef) or not tool.writes or not tool.identity_fields:
            continue
        rule = built_in.get(tool.name) or derived_rule(tool)
        if rule is not None and tool.name in built_in:
            rule = replace(rule, effect_id_field=tool.effect_id_field)
        if rule is not None and rule.claim.type not in {item.claim.type for item in out}:
            out.append(rule)
    return tuple(out)
