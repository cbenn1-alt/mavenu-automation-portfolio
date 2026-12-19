# Q04 — Conversational Booking Agent: Demo Script

All data below is synthetic. The agent is scripted (deterministic rules),
not a language model, and identifies itself as automated. Use a fresh local
database for each rehearsal:

```bash
demo_dir=$(mktemp -d)
python3 run.py --port 8123 --db "$demo_dir/booking.db"
```

Open [the chat demo](http://localhost:8123/project_q04). Do not enter real
customer details.

## 1. Happy path — books in 6 exchanges

Open `/project_q04` and type:

| You | Maven (automated) |
|---|---|
| *(agent starts)* | Hello! I'm Maven, an automated booking assistant for Demo Home Services… Which service do you need — HVAC, plumbing, electrical, roofing, or landscaping? |
| `i need hvac` | Got it — hvac. What ZIP code is the job at? |
| `58102` | Thanks. What day and time work best — for example, 'Tuesday morning' or '2026-10-28'? |
| `tuesday morning` | Almost done. May I have your name for the booking? |
| `Dana Rivera` | Thanks, Dana Rivera. What's the best callback number? |
| `7015550142` | I found this opening in our booking system: Tuesday morning (slot AV-103). Should I book it for you? Please reply yes or no. |
| `yes` | You're booked! Your confirmation reference is QB-CONV-000001-001. … |

A confirmed booking closes the local chat. The confirmation does not promise a
reply or a human handoff through this terminal conversation.

Then check `/project_q04/bookings` for the adapter-confirmed row and
`GET /api/booking-agent/conversations/CONV-000001` for the full
transcript + per-turn decision log (note the masked phone).

### If a chat reply is lost

The closed chat shows the original demo conversation ID without claiming the
booking succeeded or failed. Look for that ID in **Demo bookings** or
**Demo handoff queue** before starting a new chat. If a booking row exists,
its reference is the adapter-confirmed result; do not submit the booking again.

## 2. Opportunistic filling

Type `my furnace is out, 58102, tomorrow` in one message — three slots
fill at once and the agent skips straight to asking for your name.

## 3. Decline a slot, then handle the case

In a fresh chat, send these synthetic turns in order:

```text
i need hvac
58102
tuesday morning
Demo Caller
7015550142
no
```

Only send the last turn after an offered slot appears. The chat records
`slot_declined`, closes, and says no booking was confirmed and no staff
were called or messaged. The caller must contact the business directly if
they need help. The demo does not schedule an appointment in this case.

1. Open [Handoff queue](http://localhost:8123/project_q04/handoffs).
   In **Open**, confirm the case shows HVAC and the requested window.
   The list shows whether ZIP and contact details were captured, and a
   transcript entry count. It does not display those values or the transcript.
2. Select **Claim**. Once saved, follow **Open claimed handoffs** to find the same
   conversation. Verify the latest UTC move is `open → claimed`.
3. Select **Resolve**, then follow **Open resolved handoffs** once saved. Verify the latest UTC
   move is `claimed → resolved`. This records an operator decision only.
   It does not reopen the chat, contact anyone, or create a booking.
4. Open [Bookings](http://localhost:8123/project_q04/bookings) and verify
   no booking was added for the declined conversation.

### When two operators open the same case

Open the **Open** queue in two tabs before claiming the case. Claim it in
the first tab, then select **Claim** in the second without refreshing. The
second attempt is rejected because the case already moved; it adds no
second status move. Refresh and look in **Claimed** or **Resolved** instead
of retrying from the old view. The same rule applies if both tabs try to
resolve a claimed case.

## 4. Other reasons

An unrecognized response such as `asdf qwer zxcv` creates a
`low_confidence` handoff. Asking for HVAC then switching to plumbing
can create a `contradictory_input` handoff. Use fresh chats to rehearse
each case separately.

## 5. No opening in the requested window

Repeat the happy-path intake with `thursday evening` instead of
`tuesday morning`. The fixture has no matching opening. The demo closes
without offering a different time, sending a message or making a booking.
The operator handoff retains the requested window and prompts the operator
to check availability. Dates and relative windows also have no match in
the weekday-only demo fixture.

## 6. Adapter outage (via API)

```bash
# not exposed in the UI; exercise in Python:
python3 - <<'EOF'
import sys; sys.path.insert(0, "src")
from mavenu.db import get_connection, run_migrations
from mavenu import booking_agent as ba
conn = get_connection("/tmp/q04-demo.db"); run_migrations(conn)
s = ba.start_conversation(conn); pid = s["public_id"]
for m in ["hvac", "58102", "tomorrow", "Dana Rivera", "7015550142"]:
    ba.send_turn(conn, pid, m, adapter=ba.DemoBookingAdapter(fail=True))
print(ba.get_conversation(conn, pid)["state"])  # handoff
print(ba.list_bookings(conn))                   # [] — zero phantom bookings
EOF
```

If an opening was offered but the adapter cannot confirm it, the caller
sees no confirmation and no promise that staff were notified. The operator
queue tells staff to check the booking system before trying again. The
demo does not create a booking row without a confirmation reference.

## 6. What to point out to an evaluator

- The greeting self-identifies as automated (honest labeling).
- Confidence and the turn cap are visible in the decision log.
- Availability strings come from the adapter, never invented.
- A handoff records a local review case. The queue is not a staff
  notification and does not display full caller details.
