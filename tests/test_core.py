"""Unit tests for QueueMitra core logic (stdlib unittest only).

Run from the project root:  python3 -m unittest discover -s tests -v
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from queuemitra import (  # noqa: E402
    CountersBusyError,
    DuplicateTokenError,
    InvalidStateError,
    Priority,
    QueueEmptyError,
    QueueSystem,
    ServiceNotFoundError,
    TokenNotFoundError,
    TokenStatus,
    ValidationError,
)

T0 = 1_000_000.0


def make_system() -> QueueSystem:
    system = QueueSystem()
    system.add_service("admissions", "Admissions Desk", "ADM",
                       counters=1, default_service_seconds=300)
    system.add_service("fees", "Fee Counter", "FEE",
                       counters=2, default_service_seconds=240)
    return system


def issue(system, name, priority=False, service="admissions", now=T0):
    return system.issue_token(
        service, name,
        priority=Priority.PRIORITY if priority else Priority.NORMAL,
        priority_reason="senior citizen" if priority else None,
        now=now,
    )


class TestIssueAndValidation(unittest.TestCase):
    def test_token_ids_are_prefixed_and_sequential(self):
        system = make_system()
        first = issue(system, "Aarav Sharma")
        second = issue(system, "Priya Singh")
        fee = issue(system, "Kabir Malhotra", service="fees")
        self.assertEqual((first.token_id, second.token_id, fee.token_id),
                         ("ADM-001", "ADM-002", "FEE-001"))
        self.assertEqual(first.status, TokenStatus.WAITING)

    def test_blank_name_and_unknown_service_rejected(self):
        system = make_system()
        with self.assertRaises(ValidationError):
            issue(system, "   ")
        with self.assertRaises(ServiceNotFoundError):
            issue(system, "Rohan Verma", service="canteen")
        with self.assertRaises(TokenNotFoundError):
            system.position("ADM-999")

    def test_priority_requires_reason_and_normal_rejects_reason(self):
        system = make_system()
        with self.assertRaises(ValidationError):
            system.issue_token("admissions", "Meera Nair", priority=True, now=T0)
        with self.assertRaises(ValidationError):
            system.issue_token("admissions", "Meera Nair", priority=False,
                               priority_reason="senior citizen", now=T0)

    def test_duplicate_active_token_rejected_but_allowed_after_served(self):
        system = make_system()
        token = issue(system, "Aarav Sharma")
        with self.assertRaises(DuplicateTokenError):
            issue(system, "aarav  sharma")  # same person, different spacing
        system.call_next("admissions", now=T0)
        system.mark_served(token.token_id, now=T0 + 120)
        again = issue(system, "Aarav Sharma", now=T0 + 200)
        self.assertEqual(again.token_id, "ADM-002")

    def test_invalid_service_configuration_rejected(self):
        system = make_system()
        with self.assertRaises(ValidationError):
            system.add_service("admissions", "Again", "AGN")
        with self.assertRaises(ValidationError):
            system.add_service("hostel", "Hostel Office", "ADM")  # code clash
        with self.assertRaises(ValidationError):
            system.add_service("hostel", "Hostel Office", "H", counters=1)
        with self.assertRaises(ValidationError):
            system.add_service("hostel", "Hostel Office", "HOS", counters=0)
        with self.assertRaises(ValidationError):
            system.add_service("hostel", "Hostel Office", "HOS",
                               default_service_seconds=0)

    def test_closed_service_rejects_new_tokens_but_serves_waiting(self):
        system = make_system()
        issue(system, "Aarav Sharma")
        system.set_service_open("admissions", False)
        with self.assertRaises(InvalidStateError):
            issue(system, "Priya Singh")
        called = system.call_next("admissions", now=T0)
        self.assertEqual(called.visitor_name, "Aarav Sharma")


class TestFairPriorityOrdering(unittest.TestCase):
    def test_two_priority_then_one_normal_interleaving(self):
        system = make_system()
        issue(system, "Normal One")
        issue(system, "Normal Two")
        issue(system, "Priority One", priority=True)
        issue(system, "Priority Two", priority=True)
        issue(system, "Priority Three", priority=True)
        order = [t.visitor_name for t in system.waiting_tokens("admissions")]
        self.assertEqual(order, [
            "Priority One", "Priority Two",   # priority goes first...
            "Normal One",                      # ...but the 3rd slot is normal
            "Priority Three", "Normal Two",
        ])

    def test_call_sequence_matches_promised_order_and_never_starves(self):
        system = make_system()
        issue(system, "Normal One")
        for i in range(1, 6):
            issue(system, f"Priority {i}", priority=True)
        promised = [t.token_id for t in system.waiting_tokens("admissions")]
        called_order = []
        now = T0
        while system.waiting_tokens("admissions"):
            token = system.call_next("admissions", now=now)
            called_order.append(token.token_id)
            now += 60
            system.mark_served(token.token_id, now=now)
        self.assertEqual(called_order, promised)
        # Normal One was overtaken by at most two priority tokens.
        self.assertLessEqual(called_order.index("ADM-001"), 2)

    def test_priority_only_queue_is_plain_fifo(self):
        system = make_system()
        issue(system, "Priority One", priority=True)
        issue(system, "Priority Two", priority=True)
        issue(system, "Priority Three", priority=True)
        order = [t.visitor_name for t in system.waiting_tokens("admissions")]
        self.assertEqual(order, ["Priority One", "Priority Two",
                                 "Priority Three"])


class TestWaitTimeEstimation(unittest.TestCase):
    def test_default_average_used_before_anyone_is_served(self):
        system = make_system()
        issue(system, "Aarav Sharma")
        second = issue(system, "Priya Singh")
        third = issue(system, "Neha Gupta")
        self.assertEqual(system.estimated_wait_seconds(second.token_id), 300)
        info = system.position(third.token_id)
        self.assertEqual((info.position, info.tokens_ahead), (3, 2))
        self.assertEqual(info.estimated_wait_seconds, 600)

    def test_rolling_average_replaces_default_after_service(self):
        system = make_system()
        first = issue(system, "Aarav Sharma")
        second = issue(system, "Priya Singh")
        system.call_next("admissions", now=T0)
        # While Aarav is at the counter, Priya waits one service round.
        self.assertEqual(system.estimated_wait_seconds(second.token_id), 300)
        system.mark_served(first.token_id, now=T0 + 120)  # served in 2 min
        issue(system, "Neha Gupta", now=T0 + 120)
        # Average is now the single observed 120s, not the 300s default.
        self.assertEqual(
            system.get_service("admissions").average_service_seconds, 120)
        self.assertEqual(system.estimated_wait_seconds(second.token_id), 0)
        neha = system.waiting_tokens("admissions")[-1]
        self.assertEqual(system.estimated_wait_seconds(neha.token_id), 120)

    def test_parallel_counters_shorten_the_estimate(self):
        system = make_system()  # fees: 2 counters, 240s default
        tokens = [issue(system, name, service="fees") for name in
                  ("Kabir Malhotra", "Ananya Iyer", "Dev Patel",
                   "Ishita Rao", "Rohan Verma")]
        # First two can be called immediately, next two after one round.
        waits = [system.estimated_wait_seconds(t.token_id) for t in tokens]
        self.assertEqual(waits, [0, 0, 240, 240, 480])


class TestServingLifecycle(unittest.TestCase):
    def test_call_next_empty_and_busy_counter_errors(self):
        system = make_system()
        with self.assertRaises(QueueEmptyError):
            system.call_next("admissions", now=T0)
        issue(system, "Aarav Sharma")
        issue(system, "Priya Singh")
        system.call_next("admissions", now=T0)
        with self.assertRaises(CountersBusyError):
            system.call_next("admissions", now=T0)

    def test_no_show_requeues_once_at_back_then_expires(self):
        system = make_system()
        first = issue(system, "Aarav Sharma")
        issue(system, "Priya Singh")
        system.call_next("admissions", now=T0)
        requeued = system.mark_no_show(first.token_id, now=T0)
        self.assertEqual(requeued.status, TokenStatus.WAITING)
        self.assertEqual(requeued.no_show_count, 1)
        # Back of the lane: Priya is now ahead of Aarav.
        order = [t.visitor_name for t in system.waiting_tokens("admissions")]
        self.assertEqual(order, ["Priya Singh", "Aarav Sharma"])

        system.call_next("admissions", now=T0)          # Priya
        priya = system.called_tokens("admissions")[0]
        system.mark_served(priya.token_id, now=T0 + 60)
        system.call_next("admissions", now=T0 + 60)     # Aarav again
        expired = system.mark_no_show(first.token_id, now=T0 + 60)
        self.assertEqual(expired.status, TokenStatus.EXPIRED)
        self.assertEqual(system.waiting_tokens("admissions"), [])

    def test_cancel_waiting_and_terminal_tokens(self):
        system = make_system()
        first = issue(system, "Aarav Sharma")
        second = issue(system, "Priya Singh")
        system.cancel_token(first.token_id, now=T0)
        self.assertEqual(system.position(second.token_id).position, 1)
        with self.assertRaises(InvalidStateError):
            system.cancel_token(first.token_id, now=T0)

    def test_invalid_state_transitions_rejected(self):
        system = make_system()
        token = issue(system, "Aarav Sharma")
        with self.assertRaises(InvalidStateError):
            system.mark_served(token.token_id, now=T0)   # not called yet
        with self.assertRaises(InvalidStateError):
            system.mark_no_show(token.token_id, now=T0)  # not called yet
        system.call_next("admissions", now=T0)
        with self.assertRaises(ValidationError):
            system.mark_served(token.token_id, now=T0,
                               service_duration_seconds=0)
        with self.assertRaises(ValidationError):
            system.mark_served(token.token_id, now=T0 - 10)  # before call


if __name__ == "__main__":
    unittest.main()
