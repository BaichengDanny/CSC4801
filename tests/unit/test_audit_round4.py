"""Regressions for confirmed Round 4 audit findings #65, #68, and #69."""
import pytest


def login(client, email, role):
    return client.post('/api/auth/login', json={
        'email': email, 'password': 'DemoPass123!', 'role': role,
    })


def test_overflowing_if_modified_since_stays_200(app):
    client = app.test_client()
    for value in (
        'Fri, 01 Jan 9999999999 00:00:00 GMT',
        'Fri, 01 Jan 2020 00:00:00 +9999999999999',
        'Fri, 01 Jan 2020 00:00:00 GMT',
        'not-a-date',
    ):
        response = client.get('/sign-in', headers={'If-Modified-Since': value})
        assert response.status_code == 200, value
    assert client.get('/candidate/dashboard', headers={
        'If-Modified-Since': 'Fri, 01 Jan 9999999999 00:00:00 GMT',
    }).status_code == 200


def test_idn_email_register_and_login_share_one_account(app):
    from recruiting.accounts import authenticate, register
    from recruiting.errors import DomainError

    unicode_email = 'ana@bücher.example'
    punycode_email = 'ana@xn--bcher-kva.example'
    created = register(unicode_email, 'DemoPass123!', 'Candidate', 'Ana Bücher')
    assert created['email'] == punycode_email
    assert authenticate(punycode_email, 'DemoPass123!')['id'] == created['id']
    assert authenticate(unicode_email, 'DemoPass123!')['id'] == created['id']

    reverse = register('bo@xn--bcher-kva.example', 'DemoPass123!', 'Candidate', 'Bo Bücher')
    assert reverse['email'] == punycode_email.replace('ana@', 'bo@')
    assert authenticate('bo@bücher.example', 'DemoPass123!')['id'] == reverse['id']

    with pytest.raises(DomainError) as error:
        register('ana@bücher.example', 'DemoPass123!', 'Candidate', 'Duplicate')
    assert error.value.status == 409


def test_status_undo_requires_expected_status(people):
    from recruiting import jobs
    from recruiting.errors import DomainError

    employer = people['employer']
    candidate = people['candidate']
    job = jobs.create_job(employer, 'Round Four', 'Details', ['python'])
    application = jobs.apply(candidate, job['id'])
    jobs.set_status(employer, application['id'], 'Interviewing')
    jobs.set_status(employer, application['id'], 'Accepted')
    with pytest.raises(DomainError) as error:
        jobs.set_status(
            employer, application['id'], 'Pending', expected_status='Interviewing',
        )
    assert error.value.status == 409
    assert error.value.message == 'That application status was already changed.'
    assert jobs.application(candidate, application['id'])['status'] == 'Accepted'
    restored = jobs.set_status(
        employer, application['id'], 'Pending', expected_status='Accepted',
    )
    assert restored['status'] == 'Pending'


def test_api_status_expected_mismatch_returns_snapshot(app, people):
    from recruiting import jobs

    employer = people['employer']
    candidate = people['candidate']
    job = jobs.create_job(employer, 'Snapshot Gate', 'Details', ['python'])
    application = jobs.apply(candidate, job['id'])
    jobs.set_status(employer, application['id'], 'Interviewing')
    jobs.set_status(employer, application['id'], 'Accepted')

    client = app.test_client()
    assert login(client, 'north@example.test', 'Employer').status_code == 200
    response = client.post(
        f'/api/employer/applications/{application["id"]}/status',
        json={'status': 'Pending', 'expectedStatus': 'Interviewing'},
    )
    assert response.status_code == 409
    payload = response.get_json()
    assert payload['message'] == 'That application status was already changed.'
    assert payload['snapshot']['ok'] is True
    match = next(
        item for item in payload['snapshot']['state']['applications']
        if item['id'] == str(application['id'])
    )
    assert match['status'] == 'Accepted'
