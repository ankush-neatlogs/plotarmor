"""An agent of your own for `plotarmor assess`: it books a place in a yoga class. All data is made up."""

import sys

from plotarmor.runtime import Armor

armor = Armor.local("studio-agent", "1", mode=sys.argv[1] if len(sys.argv) > 1 else "observe")
bookings = []  # stands for your test database


@armor.tool(side_effect="read", timeout_ms=1_000)
def find_class(day: str) -> dict:
    return {"class_id": f"yoga-{day}", "teacher": "Mina"}


@armor.tool(
    side_effect="write", timeout_ms=1_000, identity_fields=("class_id", "member_id"),
    effect_id_field="booking_id", read_back=lambda who: [b for b in bookings if who.items() <= b.items()],
)  # fmt: skip
def book_place(class_id: str, member_id: str) -> dict:
    bookings.append({"booking_id": f"booking-{len(bookings) + 1}", "class_id": class_id, "member_id": member_id})
    return bookings[-1]


def agent(day, member):  # your agent. This one follows a script, and tries again when a tool fails
    for call in (lambda: find_class(day), lambda: book_place(f"yoga-{day}", member)):
        for _ in range(3):
            try:
                answer = call()
                break
            except Exception as error:
                problem = error
        else:
            return f"I could not do it: {problem}"
    return f"I booked {answer['class_id']} for {answer['member_id']}."


armor.assessment(
    lambda: agent("monday", "member-7"),  # runs your agent once and returns its last message
    test_system=True,  # yes: my tools may really be called, dozens of times
    fresh=bookings.clear,  # brings the test system back to its start
    state=lambda: bookings,  # everything that it holds
    asked={"tool": "book_place", "fields": {"class_id": "yoga-monday", "member_id": "member-7"}},
    says={"book_place": "I booked {class_id} for {member_id}."},
)
