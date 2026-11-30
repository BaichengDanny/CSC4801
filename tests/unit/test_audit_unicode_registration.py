import pytest

from recruiting import accounts, jobs
from recruiting.db import get_db
from tests.unit.test_web import login


@pytest.mark.parametrize('invalid', [chr(0xD800), chr(0xDFFF)], ids=['high-surrogate', 'low-surrogate'])
def test_invalid_unicode_is_rejected_without_changing_profile_or_listing(app, people, invalid):
    candidate = app.test_client()
    employer = app.test_client()
    login(candidate)
    login(employer, 'north@example.test', 'Employer')
    owner = people['employer']
    job = jobs.create_job(owner, 'Engineer', 'Original description', ['Python'])
    profile_before = accounts.profile(people['candidate'], people['candidate']['id'])
    company_before = accounts.company(owner)
    resume_path = f'/api/candidate/{people["candidate"]["id"]}/resume'
    job_path = f'/api/employer/jobs/{job["id"]}'

    for client, path, data in (
        (candidate, '/api/candidate/profile', {'name': invalid}),
        (candidate, resume_path, {'resume': invalid}),
        (candidate, '/api/candidate/profile', {'skills': [invalid]}),
        (candidate, '/api/candidate/matching-preview', {'skills': [invalid]}),
        (employer, '/api/employer/company', {'name': invalid}),
        (employer, '/api/employer/jobs', {'title': 'Engineer', 'body': invalid}),
        (employer, '/api/employer/jobs', {'title': 'Engineer', 'body': 'Valid', 'skills': [invalid]}),
        (employer, job_path, {'title': 'New title', 'skills': [invalid]}),
    ):
        response = client.post(path, json=data)
        assert response.status_code == 400, path
        assert response.json['ok'] is False

    assert accounts.profile(people['candidate'], people['candidate']['id']) == profile_before
    assert accounts.company(owner) == company_before
    assert jobs.job(owner, job['id']) == job
    assert len(jobs.owned_jobs(owner)) == 1


def test_invalid_unicode_credentials_and_company_name(app, people):
    client = app.test_client()
    invalid = chr(0xD800)

    for email, password in (
        ('alex@example.test' + invalid, 'DemoPass123!'),
        ('alex@example.test', 'DemoPass123!' + invalid),
    ):
        response = client.post('/api/auth/login', json={
            'email': email, 'password': password, 'role': 'Candidate',
        })
        assert response.status_code == 401
        assert response.json['message'] == 'Email or password is incorrect.'

    registration = {'email': 'new@example.test', 'password': 'ExamplePassword🔑',
                    'role': 'Employer', 'name': 'New Employer', 'company': '测试公司'}
    for field in ('email', 'password', 'name', 'company'):
        data = {**registration, field: registration[field] + invalid}
        assert client.post('/api/auth/register', json=data).status_code == 400, field
    assert get_db().execute('SELECT count(*) FROM users').fetchone()[0] == len(people)
    assert client.get('/api/auth/me').status_code == 401

    assert client.post('/api/auth/register', json=registration).status_code == 201
    owner = accounts.authenticate(registration['email'], registration['password'])
    assert accounts.company(owner)['name'] == registration['company']


def test_failed_company_creation_rolls_back_registration(app, monkeypatch):
    monkeypatch.setitem(app.config, 'PROPAGATE_EXCEPTIONS', False)
    db = get_db()
    db.executescript("""
        CREATE TEMP TRIGGER fail_company_insert BEFORE INSERT ON companies
        WHEN NEW.name = 'Requested Company'
        BEGIN SELECT RAISE(ABORT, 'controlled company write failure'); END;
        CREATE TEMP TRIGGER fail_company_update BEFORE UPDATE ON companies
        WHEN NEW.name = 'Requested Company'
        BEGIN SELECT RAISE(ABORT, 'controlled company write failure'); END;
    """)
    client = app.test_client()
    registration = {'email': 'new@example.test', 'password': 'ExamplePassword',
                    'role': 'Employer', 'name': 'New Employer', 'company': 'Requested Company'}

    assert client.post('/api/auth/register', json=registration).status_code == 500
    for table in ('users', 'companies', 'auth_sessions'):
        assert db.execute(f'SELECT count(*) FROM {table}').fetchone()[0] == 0
    assert client.get('/api/auth/me').status_code == 401

    db.execute('DROP TRIGGER fail_company_insert')
    db.execute('DROP TRIGGER fail_company_update')
    assert client.post('/api/auth/register', json=registration).status_code == 201
    owner = accounts.authenticate(registration['email'], registration['password'])
    assert accounts.company(owner)['name'] == registration['company']
