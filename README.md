# QueueMitra

**▶ Live demo:** [https://devojeet12422.github.io/queuemitra.html](https://devojeet12422.github.io/queuemitra.html) — try it in your browser, no sign-in. The demo re-implements the core logic in JavaScript for instant access; this repo holds the full Python version.

Campus office / service-desk queue tokens with live wait-time estimation,
fair priority for differently-abled visitors and senior citizens, and
no-show handling.

> **Status:** published with unit tests and a live browser demo (link above).
> The core logic is dependency-free Python 3.12 (standard library only),
> with a scripted + interactive CLI demo and a single-file offline HTML
> demo that mirrors the same rules in JavaScript.

## Problem

Campus offices — admissions, fee counter, library help desk, hostel
office — usually run on physical lines or paper tokens. That means:

- nobody knows how long they will actually wait, so people crowd the
  counter "just in case" or miss their turn;
- differently-abled visitors and senior citizens either stand in the
  same long line or are waved ahead ad hoc, which feels unfair to
  everyone who has been waiting;
- when a token is called and nobody shows up, staff have no consistent
  rule — the token is lost, or the person reappears and argues their way
  back to the front.

## Solution

QueueMitra issues numbered tokens per service and keeps a live,
explainable order for each queue:

- **Multiple services, multiple counters.** Each service (Admissions
  Desk, Fee Counter, Library Help, …) has its own queue and can have
  several parallel counters serving it.
- **Fair priority (2 : 1 interleaving).** Priority tokens
  (differently-abled visitors, senior citizens) go ahead of the normal
  lane, but at most **two priority tokens are called in a row while a
  normal token is waiting** — the third call goes to the front normal
  token. A normal token can therefore be overtaken by at most two
  priority tokens after joining, so priority is real but nobody starves.
  If only one lane has people waiting, it is served in plain FIFO order.
- **Live wait-time estimates.** Each estimate is
  `rounds_ahead × rolling_average_service_time`, where the rolling
  average is the mean of the last 10 completed service durations for
  that service (falling back to a configured default before anyone has
  been served), and `rounds_ahead` accounts for tokens ahead in the
  effective order, tokens already at a counter, and how many counters
  run in parallel.
- **No-show handling.** A called token that doesn't show is requeued
  **once**, at the back of its own lane. A second no-show expires the
  token and the visitor takes a fresh one.
- **Everyday operations:** issue token, call next, mark served, mark
  no-show, cancel token, position lookup, open/close a service to new
  tokens, and per-service stats.
- **Validation with clear errors:** blank names, unknown services,
  priority without a recorded reason, duplicate active tokens for the
  same person at the same service, calling next when the queue is empty
  or every counter is busy, and illegal state transitions (e.g. marking
  a waiting token served) all fail with specific, readable errors.

## Architecture

```
queuemitra/
├── queuemitra/
│   ├── __init__.py   # public API re-exports
│   ├── core.py       # all queue logic: services, tokens, ordering,
│   │                 # wait estimation, lifecycle, validation
│   ├── cli.py        # scripted end-to-end demo + interactive mode
│   └── __main__.py   # `python3 -m queuemitra` shortcut
├── tests/
│   └── test_core.py  # 16 unittest tests (stdlib only)
├── README.md
├── LICENSE           # MIT
├── requirements.txt  # empty on purpose: standard library only
└── .gitignore
```

Design choices worth noting:

- **Pure core, thin shells.** `core.py` has no I/O. The CLI (and the
  HTML demo, which re-implements the same rules in JS) are just
  front-ends, so a FastAPI/Flask layer could wrap the same core later
  without changing the rules.
- **Injectable clock.** Every mutating method accepts an optional `now`
  (epoch seconds). Tests and the scripted demo pass explicit times, so
  behaviour is deterministic; real callers omit it and get wall-clock
  time.
- **Effective order is computed, not stored.** Waiting tokens keep a
  FIFO sequence number within their lane; the call order is derived by
  interleaving the two lanes under the 2:1 rule and the current
  priority streak. Position lookup, wait estimates and `call_next` all
  read the same derived order, so what a visitor is told is exactly
  what will happen.
- **Typed errors.** `ValidationError`, `DuplicateTokenError`,
  `QueueEmptyError`, `CountersBusyError`, `InvalidStateError`, etc.,
  all under a common `QueueMitraError`, so a UI can show the message
  verbatim.

## Run it

Requires Python 3.12+. No packages to install
(`requirements.txt` documents the stdlib-only constraint).

```bash
cd queuemitra

# Scripted end-to-end demo (simulated clock: priority interleaving,
# rolling-average estimates, no-show requeue, cancellation,
# a 2-counter service, and validation errors)
python3 -m queuemitra.cli

# Or drive the queues yourself
python3 -m queuemitra.cli --interactive
#   join admissions Aarav Sharma
#   join admissions Ramesh Chandra priority: senior citizen
#   show admissions
#   next admissions
#   served ADM-002
#   noshow ADM-001
#   cancel ADM-003

# Tests
python3 -m unittest discover -s tests -v
```

There is also a single-file offline browser demo
(`demos/queuemitra.html` alongside this project folder): open it in any
browser — no server or network needed. It seeds three services, lets
you add your own services and visitors, join queues (including priority
with a reason), call next, mark served/no-show, cancel, and watch
positions and wait estimates update live. Because a real service takes
minutes, the demo asks for a *simulated* service time when a token is
marked served, which feeds the same rolling average as the Python core.

## Interview talking points

1. **Fairness vs. priority is a scheduling problem.** Strict priority
   starves the normal lane; strict FIFO ignores accessibility. The 2:1
   interleaving bounds how long a normal token can be overtaken (at
   most two priority calls after joining) while still moving priority
   visitors near the front — the same intuition as weighted fair
   queueing / stride scheduling in operating systems, applied to a
   campus counter. The streak only counts when a normal visitor was
   actually made to wait, so an empty normal lane never "uses up"
   anyone's turn.
2. **Estimates must stay honest as conditions change.** Instead of a
   fixed "5 minutes per person", the estimate uses a rolling average
   of the last 10 real service durations per service, divides by the
   number of parallel counters, and counts people already at counters.
   The window size is a deliberate trade-off: too small and one slow
   case whipsaws every estimate; too large and the estimate lags when
   a counter slows down at peak hour.
3. **State machine + deterministic tests.** A token moves
   `waiting → called → served / cancelled / expired`, with exactly one
   `called → waiting` requeue for a no-show; every other transition is
   rejected. Because time is injected rather than read from the wall
   clock inside the logic, the 16 unit tests can assert exact call
   orders and exact wait estimates (e.g. `[0, 0, 240, 240, 480]` seconds
   for five people at a 2-counter service) with no sleeps or flakiness.

## Future scope

- Persist queues (SQLite) and serve them over HTTP so visitors can join
  from their phones and get a "you're next" notification (SMS/WhatsApp).
- QR-code token slips and a public display board per counter.
- Per-service analytics: peak hours, average wait by hour, no-show
  rate — to decide counter staffing.
- Appointment slots blended with walk-in tokens, and priority
  verification at issue time.
- Multi-campus / multi-office tenancy with staff logins and roles.

## License

MIT © Devojeet Dey. See [LICENSE](LICENSE).
