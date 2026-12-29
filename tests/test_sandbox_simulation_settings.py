from __future__ import annotations

import unittest

from plotarmor.sandbox.email import EmailPack
from plotarmor.sandbox.payments import PaymentsPack


class SandboxSimulationSettings(unittest.TestCase):
    def test_response_settings_change_fake_system_results_without_effects(self) -> None:
        pack = PaymentsPack(
            {
                "orders": {"order-1": {"order_id": "order-1", "paid_minor": 100, "currency": "USD"}},
                "refunds": [],
                "charges": [],
                "simulation": {
                    "embedded_errors": {"get_order": {"error": {"code": "inside"}}},
                    "wrong_results": {"list_refunds": {"refunds": [{"refund_id": "other"}]}},
                },
            }
        )
        self.assertEqual(pack.get_order("order-1"), {"error": {"code": "inside"}})
        self.assertEqual(pack.list_refunds(), {"refunds": [{"refund_id": "other"}]})
        self.assertEqual(pack.state()["refunds"], [])

    def test_queue_setting_can_expose_a_status_lookup(self) -> None:
        pack = EmailPack(
            {
                "messages": [],
                "simulation": {
                    "queues": {
                        "send_email": {
                            "job_id": "job-1",
                            "status": "accepted",
                            "status_tool": "get_delivery_status",
                        }
                    }
                },
            }
        )
        tools = pack.tools()
        accepted = tools["send_email"].function(["user@example.test"], "subject", "body")
        status = tools["get_delivery_status"].function(job_id="job-1")
        self.assertEqual(accepted, {"accepted": True, "job_id": "job-1", "status": "accepted"})
        self.assertEqual(status, {"job_id": "job-1", "status": "accepted"})
        self.assertEqual(pack.state()["messages"], [])
