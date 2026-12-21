"""Core queue logic for QueueMitra.

QueueMitra models campus office / service-desk queues:

* several independent services (Admissions, Fee Counter, Library Help, ...),
  each with one or more parallel counters serving the same queue;
* token issue with an optional priority flag (differently-abled visitors
  and senior citizens);
* a fair priority rule (see below) so priority visitors are seen sooner
  without starving everyone else;
* wait-time estimates from a rolling average of recent service times;
* call-next, mark-served, no-show handling, cancellation and position
  lookup.

Fair priority rule
------------------
Waiting tokens sit in two FIFO lanes per service: priority and normal.
Tokens are called in a repeating **2 priority : 1 normal** pattern
whenever both lanes have people waiting.  Concretely, after two priority
tokens have been called while a normal token was waiting, the next call
must go to the front normal token.  A normal token can therefore be
overtaken by at most two priority tokens after it joins, while a priority
token still jumps ahead of most of the normal lane.  If only one lane has
people waiting, that lane is served in plain FIFO order (nobody is kept
waiting to preserve a pattern).

Wait-time estimate
------------------
``estimated_wait = rounds_ahead * rolling_average_service_time`` where
``rounds_ahead = (tokens_ahead_in_effective_order + tokens_in_service)
 // counters`` and the rolling average is the mean of the last
:data:`ROLLING_WINDOW` completed (positive) service durations for that
service, falling back to the service's configured default before any
token has been served.

No-shows
--------
A called token that does not show up is requeued **once**, at the back of
its own lane.  A second no-show expires the token; the visitor must take
a fresh token.

Time handling
-------------
Every mutating method accepts an optional ``now`` (epoch seconds).  Tests
and the CLI demo pass explicit values so behaviour is deterministic; real
callers can omit it and wall-clock time is used.  Only the Python standard
library is used.
"""

from __future__ import annotations

import time
from collections import deque
from dataclasses import dataclass, field
from enum import Enum
from statistics import mean
from typing import Deque, Dict, List, Optional, Union

__all__ = [
    "PRIORITY_RATIO",
    "ROLLING_WINDOW",
    "MAX_NO_SHOWS_BEFORE_EXPIRY",
    "QueueMitraError",
    "ValidationError",
    "ServiceNotFoundError",
    "TokenNotFoundError",
    "DuplicateTokenError",
    "InvalidStateError",
    "QueueEmptyError",
    "CountersBusyError",
    "Priority",
    "TokenStatus",
    "Service",
    "Token",
    "PositionInfo",
    "QueueSystem",
]

#: Priority tokens called per normal token when both lanes are waiting.
PRIORITY_RATIO = 2
#: Number of recent service durations kept for the rolling average.
ROLLING_WINDOW = 10
#: A token is requeued on its first no-show and expires on the second.
MAX_NO_SHOWS_BEFORE_EXPIRY = 2

_MAX_NAME_LENGTH = 80
_MAX_SERVICE_NAME_LENGTH = 60


# --------------------------------------------------------------------------
# Errors
# --------------------------------------------------------------------------
class QueueMitraError(Exception):
    """Base class for all QueueMitra errors."""


class ValidationError(QueueMitraError, ValueError):
    """Caller supplied invalid input (blank name, bad counter count, ...)."""


class ServiceNotFoundError(QueueMitraError):
    """Referenced service id does not exist."""


class TokenNotFoundError(QueueMitraError):
    """Referenced token id does not exist."""


class DuplicateTokenError(QueueMitraError):
    """Same person already holds an active token for the same service."""


class InvalidStateError(QueueMitraError):
    """Operation is not allowed for the token/service in its current state."""


class QueueEmptyError(InvalidStateError):
    """call_next was attempted with nobody waiting."""


class CountersBusyError(InvalidStateError):
    """call_next was attempted while every counter is already serving."""


# --------------------------------------------------------------------------
# Value types
# --------------------------------------------------------------------------
class Priority(Enum):
    NORMAL = "normal"
    PRIORITY = "priority"  # differently-abled visitor / senior citizen

    @classmethod
    def coerce(cls, value: Union["Priority", bool, str]) -> "Priority":
        if isinstance(value, cls):
            return value
        if isinstance(value, bool):
            return cls.PRIORITY if value else cls.NORMAL
        if isinstance(value, str):
            lowered = value.strip().lower()
            if lowered in ("priority", "high", "yes", "true"):
                return cls.PRIORITY
            if lowered in ("normal", "regular", "no", "false"):
                return cls.NORMAL
        raise ValidationError(
            "priority must be True/False, 'priority'/'normal', or a Priority"
        )


class TokenStatus(Enum):
    WAITING = "waiting"
    CALLED = "called"          # at a counter, being served
    SERVED = "served"
    CANCELLED = "cancelled"
    EXPIRED = "expired"        # second no-show

    @property
    def is_active(self) -> bool:
        return self in (TokenStatus.WAITING, TokenStatus.CALLED)

    @property
    def is_terminal(self) -> bool:
        return not self.is_active


@dataclass
class Service:
    """One service queue, e.g. the Fee Counter with two parallel counters."""

    service_id: str
    name: str
    code: str  # token prefix, e.g. "FEE" -> FEE-001
    counters: int = 1
    default_service_seconds: float = 300.0
    is_open: bool = True
    # Internal bookkeeping (not part of the constructor contract).
    _next_number: int = field(default=1, repr=False)
    _next_sequence: int = field(default=1, repr=False)
    _priority_streak: int = field(default=0, repr=False)
    _recent_durations: Deque[float] = field(
        default_factory=lambda: deque(maxlen=ROLLING_WINDOW), repr=False
    )

    @property
    def average_service_seconds(self) -> float:
        """Rolling average of recent service times, or the default."""
        if self._recent_durations:
            return float(mean(self._recent_durations))
        return float(self.default_service_seconds)

    @property
    def served_sample_count(self) -> int:
        return len(self._recent_durations)


@dataclass
class Token:
    token_id: str
    service_id: str
    visitor_name: str
    priority: Priority
    priority_reason: Optional[str] = None
    status: TokenStatus = TokenStatus.WAITING
    issued_at: float = 0.0
    called_at: Optional[float] = None
    finished_at: Optional[float] = None
    no_show_count: int = 0
    # FIFO ordering inside the token's lane; refreshed when requeued.
    sequence: int = 0

    @property
    def is_priority(self) -> bool:
        return self.priority is Priority.PRIORITY


@dataclass(frozen=True)
class PositionInfo:
    token_id: str
    service_id: str
    status: TokenStatus
    position: Optional[int]  # 1-based in effective order; None if not waiting
    tokens_ahead: int
    estimated_wait_seconds: float


# --------------------------------------------------------------------------
# The queue system
# --------------------------------------------------------------------------
class QueueSystem:
    """Holds every service queue and applies the QueueMitra rules."""

    def __init__(self) -> None:
        self._services: Dict[str, Service] = {}
        self._tokens: Dict[str, Token] = {}

    # -- services ---------------------------------------------------------
    def add_service(
        self,
        service_id: str,
        name: str,
        code: str,
        counters: int = 1,
        default_service_seconds: float = 300.0,
    ) -> Service:
        service_id = _clean_text(service_id, "service_id", _MAX_SERVICE_NAME_LENGTH)
        name = _clean_text(name, "service name", _MAX_SERVICE_NAME_LENGTH)
        code = _clean_text(code, "service code", 6).upper()
        if not code.isalnum() or len(code) < 2:
            raise ValidationError("service code must be 2-6 letters/digits, e.g. 'FEE'")
        if service_id in self._services:
            raise ValidationError(f"service {service_id!r} already exists")
        if any(s.code == code for s in self._services.values()):
            raise ValidationError(f"service code {code!r} is already in use")
        if isinstance(counters, bool) or not isinstance(counters, int) or counters < 1:
            raise ValidationError("counters must be a positive whole number")
        if counters > 20:
            raise ValidationError("counters must be at most 20")
        if not _is_positive_number(default_service_seconds):
            raise ValidationError("default_service_seconds must be greater than 0")
        service = Service(
            service_id=service_id,
            name=name,
            code=code,
            counters=counters,
            default_service_seconds=float(default_service_seconds),
        )
        self._services[service_id] = service
        return service

    def get_service(self, service_id: str) -> Service:
        try:
            return self._services[service_id]
        except KeyError:
            raise ServiceNotFoundError(f"unknown service {service_id!r}") from None

    def list_services(self) -> List[Service]:
        return list(self._services.values())

    def set_service_open(self, service_id: str, is_open: bool) -> Service:
        """Open/close a service to *new* tokens (waiting tokens still served)."""
        service = self.get_service(service_id)
        service.is_open = bool(is_open)
        return service

    # -- issuing tokens ---------------------------------------------------
    def issue_token(
        self,
        service_id: str,
        visitor_name: str,
        priority: Union[Priority, bool, str] = Priority.NORMAL,
        priority_reason: Optional[str] = None,
        now: Optional[float] = None,
    ) -> Token:
        service = self.get_service(service_id)
        if not service.is_open:
            raise InvalidStateError(f"{service.name} is closed to new tokens")
        name = _clean_text(visitor_name, "visitor name", _MAX_NAME_LENGTH)
        prio = Priority.coerce(priority)
        reason: Optional[str] = None
        if prio is Priority.PRIORITY:
            # Priority is for differently-abled visitors / senior citizens;
            # record why so staff can see it at the counter.
            reason = _clean_text(
                priority_reason or "", "priority reason", _MAX_NAME_LENGTH
            )
        elif priority_reason:
            raise ValidationError("priority_reason given for a normal token")

        for existing in self._tokens.values():
            if (
                existing.service_id == service_id
                and existing.status.is_active
                and existing.visitor_name.casefold() == name.casefold()
            ):
                raise DuplicateTokenError(
                    f"{name} already holds active token {existing.token_id} "
                    f"for {service.name}"
                )

        token = Token(
            token_id=f"{service.code}-{service._next_number:03d}",
            service_id=service_id,
            visitor_name=name,
            priority=prio,
            priority_reason=reason,
            issued_at=_now(now),
            sequence=service._next_sequence,
        )
        service._next_number += 1
        service._next_sequence += 1
        self._tokens[token.token_id] = token
        return token

    def get_token(self, token_id: str) -> Token:
        try:
            return self._tokens[token_id]
        except KeyError:
            raise TokenNotFoundError(f"unknown token {token_id!r}") from None

    # -- ordering / position / wait estimate ------------------------------
    def waiting_tokens(self, service_id: str) -> List[Token]:
        """Waiting tokens in the order they will actually be called."""
        service = self.get_service(service_id)
        waiting = [
            t
            for t in self._tokens.values()
            if t.service_id == service_id and t.status is TokenStatus.WAITING
        ]
        priority_lane = sorted(
            (t for t in waiting if t.is_priority), key=lambda t: t.sequence
        )
        normal_lane = sorted(
            (t for t in waiting if not t.is_priority), key=lambda t: t.sequence
        )
        ordered: List[Token] = []
        streak = service._priority_streak
        while priority_lane or normal_lane:
            if priority_lane and normal_lane and streak >= PRIORITY_RATIO:
                ordered.append(normal_lane.pop(0))
                streak = 0
            elif priority_lane:
                ordered.append(priority_lane.pop(0))
                # Only count the streak when a normal visitor was actually
                # made to wait; otherwise nobody was starved.
                streak = streak + 1 if normal_lane else 0
            else:
                ordered.append(normal_lane.pop(0))
                streak = 0
        return ordered

    def called_tokens(self, service_id: str) -> List[Token]:
        self.get_service(service_id)
        return sorted(
            (
                t
                for t in self._tokens.values()
                if t.service_id == service_id and t.status is TokenStatus.CALLED
            ),
            key=lambda t: (t.called_at or 0.0, t.sequence),
        )

    def position(self, token_id: str) -> PositionInfo:
        token = self.get_token(token_id)
        service = self.get_service(token.service_id)
        if token.status is TokenStatus.CALLED:
            return PositionInfo(token_id, token.service_id, token.status, None, 0, 0.0)
        if token.status is not TokenStatus.WAITING:
            return PositionInfo(token_id, token.service_id, token.status, None, 0, 0.0)
        ordered = self.waiting_tokens(token.service_id)
        index = next(i for i, t in enumerate(ordered) if t.token_id == token_id)
        in_service = len(self.called_tokens(token.service_id))
        rounds_ahead = (index + in_service) // service.counters
        return PositionInfo(
            token_id=token_id,
            service_id=token.service_id,
            status=token.status,
            position=index + 1,
            tokens_ahead=index,
            estimated_wait_seconds=rounds_ahead * service.average_service_seconds,
        )

    def estimated_wait_seconds(self, token_id: str) -> float:
        return self.position(token_id).estimated_wait_seconds

    # -- serving ----------------------------------------------------------
    def call_next(self, service_id: str, now: Optional[float] = None) -> Token:
        service = self.get_service(service_id)
        if len(self.called_tokens(service_id)) >= service.counters:
            raise CountersBusyError(
                f"all {service.counters} counter(s) at {service.name} are busy"
            )
        ordered = self.waiting_tokens(service_id)
        if not ordered:
            raise QueueEmptyError(f"nobody is waiting at {service.name}")
        token = ordered[0]
        normal_waiting = any(
            not t.is_priority for t in ordered if t.token_id != token.token_id
        )
        if token.is_priority:
            service._priority_streak = (
                service._priority_streak + 1 if normal_waiting else 0
            )
        else:
            service._priority_streak = 0
        token.status = TokenStatus.CALLED
        token.called_at = _now(now)
        return token

    def mark_served(
        self,
        token_id: str,
        now: Optional[float] = None,
        service_duration_seconds: Optional[float] = None,
    ) -> Token:
        """Finish a called token and feed its duration into the average.

        The duration defaults to ``now - called_at``; demos may pass an
        explicit simulated duration.  Measured durations under one second
        are not recorded (an instant click in a demo must not collapse the
        estimate), but an explicitly passed non-positive duration is an
        error.
        """
        token = self.get_token(token_id)
        if token.status is not TokenStatus.CALLED:
            raise InvalidStateError(
                f"token {token_id} is {token.status.value}, not called; "
                "only a called token can be marked served"
            )
        finished = _now(now)
        if service_duration_seconds is not None:
            if not _is_positive_number(service_duration_seconds):
                raise ValidationError("service_duration_seconds must be greater than 0")
            duration = float(service_duration_seconds)
        else:
            duration = finished - (token.called_at or finished)
            if duration < 0:
                raise ValidationError("finish time is before the token was called")
        token.status = TokenStatus.SERVED
        token.finished_at = finished
        if duration >= 1.0:
            self.get_service(token.service_id)._recent_durations.append(duration)
        return token

    def mark_no_show(self, token_id: str, now: Optional[float] = None) -> Token:
        """Requeue a called no-show once (back of its lane); expire on repeat."""
        token = self.get_token(token_id)
        if token.status is not TokenStatus.CALLED:
            raise InvalidStateError(
                f"token {token_id} is {token.status.value}, not called; "
                "only a called token can be a no-show"
            )
        service = self.get_service(token.service_id)
        token.no_show_count += 1
        token.called_at = None
        if token.no_show_count >= MAX_NO_SHOWS_BEFORE_EXPIRY:
            token.status = TokenStatus.EXPIRED
            token.finished_at = _now(now)
        else:
            token.status = TokenStatus.WAITING
            token.sequence = service._next_sequence
            service._next_sequence += 1
        return token

    def cancel_token(self, token_id: str, now: Optional[float] = None) -> Token:
        token = self.get_token(token_id)
        if token.status.is_terminal:
            raise InvalidStateError(
                f"token {token_id} is already {token.status.value} and "
                "cannot be cancelled"
            )
        token.status = TokenStatus.CANCELLED
        token.finished_at = _now(now)
        token.called_at = None
        return token

    # -- reporting --------------------------------------------------------
    def service_stats(self, service_id: str) -> Dict[str, object]:
        service = self.get_service(service_id)
        tokens = [t for t in self._tokens.values() if t.service_id == service_id]
        counts = {status.value: 0 for status in TokenStatus}
        for token in tokens:
            counts[token.status.value] += 1
        return {
            "service_id": service_id,
            "name": service.name,
            "counters": service.counters,
            "is_open": service.is_open,
            "average_service_seconds": service.average_service_seconds,
            "average_based_on": service.served_sample_count,
            **counts,
        }


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------
def _now(now: Optional[float]) -> float:
    return time.time() if now is None else float(now)


def _is_positive_number(value: object) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and value > 0
    )


def _clean_text(value: object, label: str, max_length: int) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValidationError(f"{label} must not be blank")
    cleaned = " ".join(value.split())
    if len(cleaned) > max_length:
        raise ValidationError(f"{label} must be at most {max_length} characters")
    return cleaned
