# Q01 — Demo Script

A five-minute walkthrough with synthetic data. The prototype binds only
to IPv4 loopback and does not have multi-user authentication. Keep it on
the presenter’s machine. Do not proxy or tunnel it.

Generate the fixture once and start with a fresh temporary database:

```bash
demo_dir=$(mktemp -d)
python3 scripts/missed_call_demo_csv.py > "$demo_dir/missed-calls.csv"
printf 'Fixture: %s\n' "$demo_dir/missed-calls.csv"
MAVENU_DB_PATH="$demo_dir/q01-demo.db" python3 run.py --port 8123
```

## 1. Ingest and prioritize (1 min)

At `http://127.0.0.1:8123/project_q01`, import the generated CSV and open
the callback queue. The fictional calls are dated to the previous UTC
weekday. At the top is the after-hours no-heat call (0.75); the quote
request scores 0.35 and the long-ring call without voicemail scores 0.30.
The queue combines urgency and age. Caller IDs appear masked.

## 2. Show duplicate protection and escalation (1 min)

Import **the same generated file** again without regenerating it. All three
calls are duplicates; the queue stays at three. Before claiming or recording
an outcome for the urgent call, run the sweep twice in another terminal:

```bash
curl --silent --show-error --fail -X POST http://127.0.0.1:8123/api/missed-calls/sla-sweep
curl --silent --show-error --fail -X POST http://127.0.0.1:8123/api/missed-calls/sla-sweep
```

The first response lists one call; the second lists none. The sweep only
escalates **pending** high-urgency calls over two hours old. The first sweep
records a notification stub. No message is sent.

## 3. Work the queue (2 min)

Claim the urgent call for Rosa. On a different pending call, try jumping
straight to booked: the engine rejects the transition. On Rosa’s call, log
`attempted → connected → booked`. Claiming and each transition are audited.

## 4. Close on the dashboard (1 min)

Open `/project_q01/dashboard`. Point out three missed calls, one call marked booked
(about 33% recovered by recorded outcome), one escalation, and measured time
to first callback. Marking a call booked does not create or verify an appointment.
The timestamps represent an existing backlog, not live telephony.

The urgency scorer is a ruleset, not a trained model. There is no telephony
or notification delivery integration. No TCPA review has been completed.
The fixture and operator rehearsal
do not qualify a production rollout.
