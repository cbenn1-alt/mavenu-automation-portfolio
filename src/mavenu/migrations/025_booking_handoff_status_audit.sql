CREATE TABLE booking_handoff_status_events (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    handoff_id  INTEGER NOT NULL REFERENCES booking_handoffs(id) ON DELETE CASCADE,
    from_status TEXT NOT NULL CHECK (from_status IN ('open','claimed','resolved')),
    to_status   TEXT NOT NULL CHECK (to_status IN ('open','claimed','resolved')),
    created_at  TEXT NOT NULL
);

CREATE INDEX idx_booking_handoff_status_events_handoff
    ON booking_handoff_status_events(handoff_id, id);

CREATE TRIGGER trg_booking_handoff_status_audit
AFTER UPDATE OF status ON booking_handoffs
WHEN OLD.status <> NEW.status
BEGIN
    INSERT INTO booking_handoff_status_events (handoff_id, from_status, to_status, created_at)
    VALUES (NEW.id, OLD.status, NEW.status, strftime('%Y-%m-%dT%H:%M:%S+00:00', 'now'));
END;
