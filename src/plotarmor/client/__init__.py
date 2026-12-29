"""The PlotArmor service from the agent's side: its action store and a sender for events, over HTTP.

    client = Client("https://plotarmor.example.com", os.environ["PLOTARMOR_KEY"])
    armor = Armor(
        "refund-agent", "7", mode="guard",
        organization=client.org_id, project=client.project_id,
        actions=HttpActionStore(client),
        events=EventSender(SqliteEventStore("events.db"), client),
    )

It needs nothing outside the standard library. docs/service.md has the rest.
"""

from plotarmor.client.actions import HttpActionStore
from plotarmor.client.events import EventSender
from plotarmor.client.http import Client, ServiceError

__all__ = ["Client", "EventSender", "HttpActionStore", "ServiceError"]
