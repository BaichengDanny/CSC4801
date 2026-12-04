from pathlib import Path

from recruiting import accounts, create_app, jobs, scheduling
from recruiting.db import get_db, migrate
from tests.unit.test_web import login


def test_deleted_slot_id_cannot_book_replacement(app, people):
    owner = people['employer']
    candidate = people['candidate']
    job = jobs.create_job(owner, 'Engineer', 'Build services', [])
    application = jobs.apply(candidate, job['id'])
    jobs.set_status(owner, application['id'], 'Interviewing')
    original = scheduling.create_slot(owner, job['id'], '2030-01-02T10:00:00Z', '2030-01-02T10:30:00Z')
    client = app.test_client()
    login(client)
    snapshot = client.get('/api/candidate/bootstrap').json['state']
    displayed_slot = next(slot for slot in snapshot['slots'] if slot['id'] == str(original['id']))

    scheduling.delete_slot(owner, original['id'])
    replacement = scheduling.create_slot(owner, job['id'], '2030-01-02T11:00:00Z', '2030-01-02T11:30:00Z')
    path = f'/api/candidate/applications/{application["id"]}/book'
    stale = client.post(path, json={'slotId': displayed_slot['id']})

    assert stale.status_code == 404
    assert jobs.booking_for(application['id']) is None
    assert replacement['id'] > original['id']
    booked = client.post(path, json={'slotId': replacement['id']})
    assert booked.status_code == 200
    assert jobs.booking_for(application['id'])['starts_at'] == replacement['starts_at']


def test_slot_id_migration_preserves_existing_bookings(app, tmp_path):
    legacy = create_app({'DATABASE': str(tmp_path / 'legacy.sqlite3'), 'NOW': app.config['NOW']})
    legacy.test_client_class = app.test_client_class
    migrations = Path(__file__).resolve().parents[2] / 'recruiting' / 'migrations'
    with legacy.app_context():
        db = get_db()
        db.execute('CREATE TABLE schema_migrations (version TEXT PRIMARY KEY)')
        for migration in sorted(migrations.glob('00[1-5]_*.sql')):
            db.executescript(migration.read_text(encoding='utf-8'))
            db.execute('INSERT INTO schema_migrations VALUES (?)', (migration.name,))

        owner = accounts.register('owner@example.test', 'ExamplePassword', 'Employer', 'Owner')
        candidate = accounts.register('candidate@example.test', 'ExamplePassword', 'Candidate', 'Candidate')
        job = jobs.create_job(owner, 'Engineer', 'Build services', [])
        application = jobs.apply(candidate, job['id'])
        jobs.set_status(owner, application['id'], 'Interviewing')
        reserved = scheduling.create_slot(owner, job['id'], '2030-01-02T10:00:00Z', '2030-01-02T10:30:00Z')
        available = scheduling.create_slot(owner, job['id'], '2030-01-02T11:00:00Z', '2030-01-02T11:30:00Z')
        # Build a pre-006 booking using the columns available in that schema.
        db.execute('INSERT INTO bookings(application_id, slot_id, created_at) VALUES (?, ?, ?)',
                   (application['id'], reserved['id'], int(legacy.config['NOW']().timestamp())))
        expected = jobs.booking_for(application['id'])
        client = legacy.test_client()
        signed_in = client.post('/api/auth/login', json={
            'email': candidate['email'], 'password': 'ExamplePassword', 'role': 'Candidate',
        })
        assert signed_in.status_code == 200

        migrate()
        migrate()

        assert jobs.booking_for(application['id']) == expected
        assert scheduling.slot(available['id']) == available
        assert db.execute('PRAGMA foreign_key_check').fetchall() == []
        assert client.get('/api/auth/me').status_code == 401
        scheduling.delete_slot(owner, available['id'])
        new = scheduling.create_slot(owner, job['id'], '2030-01-02T12:00:00Z', '2030-01-02T12:30:00Z')
        assert new['id'] > available['id']
