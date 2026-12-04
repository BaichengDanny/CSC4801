"""Regressions for confirmed Round 5 audit findings."""
import pytest


def login(client, email, role='Employer'):
    return client.post('/api/auth/login', json={
        'email': email, 'password': 'DemoPass123!', 'role': role,
    })


def test_long_portal_paths_return_not_found(app):
    app.config['PROPAGATE_EXCEPTIONS'] = False
    client = app.test_client()
    assert client.get('/candidate/' + ('a' * 250)).status_code == 404
    for portal, length in (('candidate', 251), ('recruiter', 260), ('shared', 260)):
        response = client.get(f'/{portal}/' + ('a' * length))
        assert response.status_code == 404, (portal, length)
        assert response.get_json()['ok'] is False


def test_email_length_is_enforced_after_lowercasing(app):
    client = app.test_client()
    email = ('İ' * 200) + '@ex.test'
    assert len(email) < 254 < len(email.lower())
    response = client.post('/api/auth/register', json={
        'email': email, 'password': 'DemoPass123!', 'role': 'Candidate', 'name': 'Expanding',
    })
    assert response.status_code == 400
    assert '254' in response.get_json()['message']


def test_registration_rejects_non_text_company(app):
    for index, company in enumerate((123, True, ['Acme'], {'a': 1})):
        response = app.test_client().post('/api/auth/register', json={
            'email': f'coercion-{index}@example.test',
            'password': 'DemoPass123!',
            'role': 'Employer',
            'name': 'Coercion',
            'company': company,
        })
        assert response.status_code == 400, company
        assert 'Company name' in response.get_json()['message']


def test_job_create_rejects_non_text_description_fields(app, people):
    client = app.test_client()
    assert login(client, 'north@example.test').status_code == 200
    for body in (False, [], {}, 123):
        response = client.post('/api/employer/jobs', json={
            'title': 'Typed job', 'body': body, 'skills': ['python'],
        })
        assert response.status_code == 400, body
        assert 'text' in response.get_json()['message']
    for location in (False, [], {}, 123):
        response = client.post('/api/employer/jobs', json={
            'title': 'Typed job', 'body': 'Details', 'location': location, 'skills': [],
        })
        assert response.status_code == 400, location
    created = client.post('/api/employer/jobs', json={
        'title': 'Typed job', 'body': 'Details', 'skills': ['python'],
    })
    assert created.status_code == 201
    assert created.get_json()['job']['body'] == 'Details'


def test_company_api_accepts_documented_description_limit(app, people):
    client = app.test_client()
    assert login(client, 'north@example.test').status_code == 200
    about = 'A' * 1000
    response = client.post('/api/employer/company', json={'name': 'Northstar', 'about': about})
    assert response.status_code == 200
    assert response.get_json()['company']['about'] == about


def test_host_with_out_of_range_port_does_not_crash(app):
    app.config['PROPAGATE_EXCEPTIONS'] = False
    client = app.test_client()
    control = client.get('/candidate', headers={'Host': '127.0.0.1:8080'})
    assert control.status_code in (308, 301, 302)
    response = client.get('/candidate', headers={'Host': '127.0.0.1:99999'})
    assert response.status_code in (308, 301, 302, 400, 404)
    assert response.status_code != 500


def test_catalog_company_sizes_are_preserved_on_save(app):
    from recruiting import accounts

    employer = accounts.register('size-preserve@example.test', 'DemoPass123!', 'Employer', 'Size Co')
    accounts.update_company(
        employer, 'Size Co', 'About Size Co',
        industry='Software', size='201–500 employees',
    )
    client = app.test_client()
    assert login(client, 'size-preserve@example.test').status_code == 200
    before = client.get('/api/employer/bootstrap').get_json()['state']['company']
    assert before['size'] == '201–500 employees'
    response = client.post('/api/employer/company', json={
        'name': before['name'],
        'about': before['about'],
        'industry': before['industry'],
        'size': '201–500 employees',
        'location': before.get('location') or '',
        'website': before.get('website') or '',
    })
    assert response.status_code == 200
    assert response.get_json()['company']['size'] == '201–500 employees'
