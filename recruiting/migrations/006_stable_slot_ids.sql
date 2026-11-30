-- Copy the child table as well so the migration can keep foreign keys enabled.
CREATE TABLE slots_new (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id INTEGER NOT NULL REFERENCES jobs(id),
    starts_at INTEGER NOT NULL,
    ends_at INTEGER NOT NULL CHECK(ends_at - starts_at = 1800)
);
INSERT INTO slots_new (id, job_id, starts_at, ends_at)
SELECT id, job_id, starts_at, ends_at FROM slots;

CREATE TABLE bookings_new (
    id INTEGER PRIMARY KEY,
    application_id INTEGER NOT NULL UNIQUE REFERENCES applications(id),
    slot_id INTEGER NOT NULL UNIQUE REFERENCES slots_new(id),
    created_at INTEGER NOT NULL DEFAULT 0
);
INSERT INTO bookings_new (id, application_id, slot_id, created_at)
SELECT id, application_id, slot_id, created_at FROM bookings;

DROP TABLE bookings;
DROP TABLE slots;
ALTER TABLE slots_new RENAME TO slots;
ALTER TABLE bookings_new RENAME TO bookings;
CREATE INDEX slots_job ON slots(job_id);

-- Old pages may still hold IDs deleted before SQLite recorded the sequence.
DELETE FROM auth_sessions;
UPDATE metadata SET value = lower(hex(randomblob(24))) WHERE key = 'session_generation';
