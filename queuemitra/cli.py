"""Command-line demo for QueueMitra.

Run the scripted end-to-end scenario (default)::

    python3 -m queuemitra.cli

or drive it yourself::

    python3 -m queuemitra.cli --interactive

The scripted scenario uses a simulated clock so the rolling-average wait
estimates change visibly without anyone actually waiting minutes.
"""

from __future__ import annotations

import argparse
import sys
from typing import List, Optional

from .core import Priority, QueueMitraError, QueueSystem, Token


def _fmt_wait(seconds: float) -> str:
    if seconds < 60:
        return f"{seconds:.0f}s"
    return f"{seconds / 60:.1f} min"


def _show_queue(system: QueueSystem, service_id: str) -> None:
    service = system.get_service(service_id)
    called = system.called_tokens(service_id)
    waiting = system.waiting_tokens(service_id)
    print(
        f"\n  {service.name} ({service.counters} counter(s), "
        f"avg service {_fmt_wait(service.average_service_seconds)} "
        f"from {service.served_sample_count} served)"
    )
    for token in called:
        print(f"    NOW SERVING  {token.token_id}  {token.visitor_name}")
    if not waiting:
        print("    (nobody waiting)")
    for token in waiting:
        info = system.position(token.token_id)
        badge = " [PRIORITY]" if token.is_priority else ""
        print(
            f"    #{info.position}  {token.token_id}  {token.visitor_name}"
            f"{badge}  est. wait {_fmt_wait(info.estimated_wait_seconds)}"
        )


def _issue(system: QueueSystem, service_id: str, name: str, now: float,
           reason: Optional[str] = None) -> Token:
    token = system.issue_token(
        service_id,
        name,
        priority=Priority.PRIORITY if reason else Priority.NORMAL,
        priority_reason=reason,
        now=now,
    )
    info = system.position(token.token_id)
    print(
        f"  issued {token.token_id} to {name}"
        + (f" (priority: {reason})" if reason else "")
        + f" -> position {info.position}, est. wait "
        + _fmt_wait(info.estimated_wait_seconds)
    )
    return token


def run_scripted_demo() -> int:
    system = QueueSystem()
    system.add_service("admissions", "Admissions Desk", "ADM",
                       counters=1, default_service_seconds=300)
    system.add_service("fees", "Fee Counter", "FEE",
                       counters=2, default_service_seconds=240)
    system.add_service("library", "Library Help", "LIB",
                       counters=1, default_service_seconds=180)

    now = 1_000_000.0  # simulated clock, epoch seconds
    print("QueueMitra scripted demo (simulated clock)")
    print("Fair priority rule: at most 2 priority tokens are called in a "
          "row while a normal token waits (2:1 interleaving).")

    print("\n1) Students and visitors join the Admissions queue")
    _issue(system, "admissions", "Aarav Sharma", now)
    _issue(system, "admissions", "Priya Singh", now)
    _issue(system, "admissions", "Ramesh Chandra", now,
           reason="senior citizen")
    _issue(system, "admissions", "Sana Khan", now,
           reason="differently-abled")
    _issue(system, "admissions", "Vikram Joshi", now,
           reason="senior citizen")
    _issue(system, "admissions", "Neha Gupta", now)
    _show_queue(system, "admissions")
    print("   Note the order: two priority tokens, then Aarav (front "
          "normal), then the third priority token — nobody starves.")

    print("\n2) Call and serve tokens; the rolling average updates")
    for minutes in (4, 6, 5):
        token = system.call_next("admissions", now=now)
        print(f"  called {token.token_id} {token.visitor_name}")
        now += minutes * 60
        system.mark_served(token.token_id, now=now)
        print(f"  served {token.token_id} in {minutes} min")
        _show_queue(system, "admissions")

    print("\n3) A no-show is requeued once, at the back of its lane")
    token = system.call_next("admissions", now=now)
    print(f"  called {token.token_id} {token.visitor_name}")
    now += 4 * 60
    system.mark_served(token.token_id, now=now)
    print(f"  served {token.token_id} in 4 min")
    token = system.call_next("admissions", now=now)
    print(f"  called {token.token_id} {token.visitor_name} ... no answer")
    system.mark_no_show(token.token_id, now=now)
    print(f"  {token.token_id} requeued behind the other normal token "
          f"(no-show #{token.no_show_count}); a second no-show would "
          "expire it")
    _show_queue(system, "admissions")

    print("\n4) Cancellation frees a place for everyone behind")
    waiting = system.waiting_tokens("admissions")
    if waiting:
        victim = waiting[0]
        system.cancel_token(victim.token_id, now=now)
        print(f"  cancelled {victim.token_id} {victim.visitor_name}")
    _show_queue(system, "admissions")

    print("\n5) A second service runs independently, with 2 counters")
    _issue(system, "fees", "Kabir Malhotra", now)
    _issue(system, "fees", "Ananya Iyer", now)
    _issue(system, "fees", "Dev Patel", now)
    _issue(system, "fees", "Lakshmi Menon", now, reason="senior citizen")
    for _ in range(2):
        token = system.call_next("fees", now=now)
        print(f"  called {token.token_id} {token.visitor_name}")
    _show_queue(system, "fees")
    try:
        system.call_next("fees", now=now)
    except QueueMitraError as exc:
        print(f"  third call correctly refused: {exc}")

    print("\n6) Validation errors are clear, not crashes")
    for attempt in (
        lambda: system.issue_token("admissions", "   ", now=now),
        lambda: system.issue_token("canteen", "Rohan Verma", now=now),
        lambda: system.issue_token("admissions", "Meera Nair",
                                   priority=True, now=now),
    ):
        try:
            attempt()
        except QueueMitraError as exc:
            print(f"  rejected: {exc}")

    print("\nFinal stats:")
    for service in system.list_services():
        print(f"  {system.service_stats(service.service_id)}")
    return 0


def run_interactive() -> int:
    system = QueueSystem()
    system.add_service("admissions", "Admissions Desk", "ADM", counters=1)
    system.add_service("fees", "Fee Counter", "FEE", counters=2,
                       default_service_seconds=240)
    system.add_service("library", "Library Help", "LIB", counters=1,
                       default_service_seconds=180)
    print("QueueMitra interactive mode. Commands:")
    print("  join <service> <name...> [priority: <reason>]")
    print("  next <service> | served <token> [minutes] | noshow <token> | "
          "cancel <token>")
    print("  show <service> | services | quit")
    print("Services: admissions, fees, library")
    while True:
        try:
            line = input("\n> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return 0
        if not line:
            continue
        parts = line.split()
        command, args = parts[0].lower(), parts[1:]
        try:
            if command in ("quit", "exit"):
                return 0
            elif command == "services":
                for service in system.list_services():
                    print(f"  {service.service_id}: {service.name} "
                          f"({service.counters} counter(s))")
            elif command == "join" and len(args) >= 2:
                rest = " ".join(args[1:])
                reason = None
                if "priority:" in rest:
                    rest, reason = (p.strip() for p in
                                    rest.split("priority:", 1))
                token = system.issue_token(
                    args[0], rest,
                    priority=Priority.PRIORITY if reason else Priority.NORMAL,
                    priority_reason=reason,
                )
                info = system.position(token.token_id)
                print(f"  {token.token_id} position {info.position}, "
                      f"est. wait {_fmt_wait(info.estimated_wait_seconds)}")
            elif command == "next" and args:
                token = system.call_next(args[0])
                print(f"  calling {token.token_id} {token.visitor_name}")
            elif command == "served" and args:
                # Optional simulated minutes, since a demo "service"
                # takes seconds; omitted = real elapsed time.
                minutes = float(args[1]) if len(args) > 1 else None
                if minutes is not None and minutes <= 0:
                    raise ValueError("minutes must be greater than 0")
                token = system.mark_served(
                    args[0],
                    service_duration_seconds=minutes * 60 if minutes else None,
                )
                print(f"  served {token.token_id}")
            elif command == "noshow" and args:
                token = system.mark_no_show(args[0])
                print(f"  {token.token_id} -> {token.status.value} "
                      f"(no-shows: {token.no_show_count})")
            elif command == "cancel" and args:
                token = system.cancel_token(args[0])
                print(f"  cancelled {token.token_id}")
            elif command == "show" and args:
                _show_queue(system, args[0])
            else:
                print("  unknown/incomplete command — see the list above")
        except (QueueMitraError, ValueError) as exc:
            print(f"  error: {exc}")


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="queuemitra", description=__doc__)
    parser.add_argument("--interactive", action="store_true",
                        help="drive the queues yourself instead of the "
                             "scripted scenario")
    args = parser.parse_args(argv)
    return run_interactive() if args.interactive else run_scripted_demo()


if __name__ == "__main__":
    sys.exit(main())
