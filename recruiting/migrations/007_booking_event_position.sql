-- Preserve the order of a booking and status changes that share a timestamp.
ALTER TABLE bookings ADD COLUMN status_event_id INTEGER REFERENCES application_events(id);
