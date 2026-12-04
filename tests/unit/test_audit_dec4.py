from concurrent.futures import ThreadPoolExecutor
import sqlite3
from threading import Barrier

import pytest

from recruiting import accounts, jobs, scheduling
from recruiting.api import _employer_payload
from recruiting.db import get_db


@pytest.mark.parametrize('offset', ['+00:00:00.5', '-00:00:00.5', '+01:00:00,0000001'])
def test_fractional_offset_creates_no_slot(people, offset):
    actor = people['employer']
    job = jobs.create_job(actor, 'Offset test', 'Details', [])
    with pytest.raises(scheduling.DomainError) as error:
        scheduling.create_slot(actor, job['id'], '2030-01-03T18:00:00' + offset,
                               '2030-01-03T18:30:00Z')
    assert error.value.status == 400
    assert get_db().execute('SELECT count(*) FROM slots').fetchone()[0] == 0


def test_snapshot_remains_consistent_during_job_deletion(app, people, monkeypatch):
    actor = people['employer']
    db = get_db()
    db.execute('PRAGMA journal_mode=WAL')
    job = jobs.create_job(actor, 'Concurrent deletion', 'Details', [])
    applicants = jobs.applicants

    def delete_after_listing(actor, job_id):
        with sqlite3.connect(app.config['DATABASE']) as writer:
            writer.execute('DELETE FROM jobs WHERE id = ?', (job_id,))
        return applicants(actor, job_id)

    monkeypatch.setattr(jobs, 'applicants', delete_after_listing)
    snapshot = _employer_payload(actor)
    assert [row['id'] for row in snapshot['state']['jobs']] == [str(job['id'])]
    assert not snapshot['state']['applications']
    assert _employer_payload(actor)['state']['jobs'] == []


def sign_in(app, actor):
    client = app.test_client()
    assert client.post('/api/auth/login', json={
        'email': actor['email'], 'password': 'DemoPass123!', 'role': actor['role'],
    }).status_code == 200
    return client


@pytest.mark.parametrize(('role', 'route', 'fields'), [
    ('candidate', '/api/candidate/profile', ({'name': 'Changed name'}, {'headline': 'Changed headline'})),
    ('employer', '/api/employer/company', ({'name': 'Changed company'}, {'about': 'Changed description'})),
])
def test_concurrent_partial_updates_preserve_both_fields(app, people, role, route, fields):
    actor = people[role]
    clients = [sign_in(app, actor), sign_in(app, actor)]
    with ThreadPoolExecutor(max_workers=2) as pool:
        for index in range(4):
            ready = Barrier(2)
            updates = [{key: value + str(index) for key, value in patch.items()} for patch in fields]

            def write(case):
                client, patch = case
                ready.wait(timeout=5)
                return client.post(route, json=patch).status_code

            assert list(pool.map(write, zip(clients, updates))) == [200, 200]
            bootstrap = clients[0].get(route.rsplit('/', 1)[0] + '/bootstrap').json['state']
            current = bootstrap['profile' if role == 'candidate' else 'company']
            assert all(current[key] == value for patch in updates for key, value in patch.items())


def interview(app, people):
    employer, candidate = people['employer'], people['candidate']
    job = jobs.create_job(employer, 'Interviews', 'Details', [])
    application = jobs.apply(candidate, job['id'])
    jobs.set_status(employer, application['id'], 'Interviewing')
    return employer, candidate, job, application


def test_booking_order_when_status_changes_share_a_second(app, people):
    employer, candidate, job, application = interview(app, people)
    slot = scheduling.create_slot(employer, job['id'], '2030-01-03T18:00:00Z', '2030-01-03T18:30:00Z')
    scheduling.book(candidate, application['id'], slot['id'])
    jobs.set_status(employer, application['id'], 'Accepted')
    app_card = sign_in(app, candidate).get('/api/candidate/bootstrap').json['state']['applications'][0]
    assert [label for label, _ in app_card['events']] == [
        'Applied', 'Moved to Interviewing', 'Interview booked', 'Accepted',
    ]


@pytest.mark.parametrize('password', ['Example\nPassword', 'Example\rPassword'])
def test_registration_rejects_credentials_a_login_input_cannot_represent(app, password):
    response = app.test_client().post('/api/auth/register', json={
        'email': 'line@example.test', 'password': password, 'role': 'Candidate', 'name': 'Demo',
    })
    assert response.status_code == 400
    assert not get_db().execute("SELECT id FROM users WHERE email = 'line@example.test'").fetchone()


@pytest.mark.parametrize('key', ['expectedStatus', 'from'])
def test_invalid_status_preconditions_do_not_change_application(app, people, key):
    employer, candidate, job, application = interview(app, people)
    client = sign_in(app, employer)
    url = f"/api/employer/applications/{application['id']}/status"
    for value in ('interviewing', None, False, []):
        response = client.post(url, json={'status': 'Accepted', key: value})
        assert response.status_code == 400
        assert jobs.application(candidate, application['id'])['status'] == 'Interviewing'
    assert client.post(url, json={'status': 'Accepted', key: 'Pending'}).status_code == 409
    assert client.post(url, json={'status': 'Accepted', key: 'Interviewing'}).status_code == 200


def test_legacy_idn_login_keeps_existing_profile_and_distinct_collisions(app):
    db = get_db()
    legacy = accounts.register('legacy@bücher.test', 'LegacyPass123!', 'Candidate', 'Legacy')
    db.execute('UPDATE users SET email = ? WHERE id = ?', ('legacy@bücher.test', legacy['id']))
    accounts.replace_resume(legacy, 'Existing resume')
    ascii_email = 'legacy@xn--bcher-kva.test'
    for email in ('legacy@bücher.test', ascii_email):
        actor = accounts.authenticate(email, 'LegacyPass123!')
        assert actor['id'] == legacy['id']
        assert accounts.profile(actor, actor['id'])['resume'] == 'Existing resume'
    with pytest.raises(accounts.DomainError) as error:
        accounts.register(ascii_email, 'OtherPass123!', 'Candidate', 'Other')
    assert error.value.status == 409
    # Model an existing canonical row created before upgrade compatibility was added.
    other = accounts.register('another@example.test', 'OtherPass123!', 'Candidate', 'Other')
    db.execute('UPDATE users SET email = ? WHERE id = ?', (ascii_email, other['id']))
    assert accounts.authenticate('legacy@bücher.test', 'LegacyPass123!')['id'] == legacy['id']
    assert accounts.authenticate(ascii_email, 'OtherPass123!')['id'] == other['id']
    with pytest.raises(accounts.DomainError) as error:
        accounts.authenticate(ascii_email, 'LegacyPass123!')
    assert error.value.status == 401
