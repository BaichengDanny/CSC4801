import pytest

from recruiting import jobs
from tests.unit.test_web import login


def test_summary_and_description_are_independent_partial_edits(app, people):
    owner = people['employer']
    job = jobs.create_job(owner, 'Engineer', 'Original full description', ['Python'],
                          listing={'summary': 'Original summary'})
    client = app.test_client()
    login(client, 'north@example.test', 'Employer')
    path = f'/api/employer/jobs/{job["id"]}'

    summary_edit = client.post(path, json={'desc': 'Updated summary'})
    assert summary_edit.status_code == 200
    assert summary_edit.json['job']['desc'] == 'Updated summary'
    assert summary_edit.json['job']['body'] == job['description']
    stored = jobs.job(owner, job['id'])
    assert stored == {**job, 'summary': 'Updated summary'}

    description_edit = client.post(path, json={'body': 'Updated full description'})
    assert description_edit.status_code == 200
    assert jobs.job(owner, job['id']) == {**stored, 'description': 'Updated full description'}

    cleared_summary = client.post(path, json={'desc': ''})
    assert cleared_summary.status_code == 200
    assert jobs.job(owner, job['id']) == {**stored, 'summary': '', 'description': 'Updated full description'}


@pytest.mark.parametrize('description', ['', '  ', None])
def test_explicit_invalid_description_rejects_the_entire_edit(app, people, description):
    owner = people['employer']
    job = jobs.create_job(owner, 'Engineer', 'Original full description', ['Python'],
                          listing={'summary': 'Original summary'})
    client = app.test_client()
    login(client, 'north@example.test', 'Employer')

    response = client.post(f'/api/employer/jobs/{job["id"]}', json={
        'body': description, 'desc': 'New summary', 'skills': ['SQL'],
    })

    assert response.status_code == 400
    assert jobs.job(owner, job['id']) == job


@pytest.mark.parametrize('field', ['type', 'status'])
@pytest.mark.parametrize('value', ['', None], ids=['empty', 'null'])
def test_explicit_invalid_listing_value_rejects_the_entire_edit(app, people, field, value):
    owner = people['employer']
    job = jobs.create_job(owner, 'Engineer', 'Original description', ['Python'],
                          listing={'job_type': 'Internship', 'posting_status': 'Closed'})
    employer = app.test_client()
    assert login(employer, owner['email'], 'Employer').status_code == 200

    response = employer.post(f'/api/employer/jobs/{job["id"]}', json={
        'title': 'Updated Engineer', 'skills': ['SQL'], field: value,
    })

    assert response.status_code == 400
    assert jobs.job(owner, job['id']) == job

    candidate = app.test_client()
    assert login(candidate).status_code == 200
    assert candidate.post('/api/candidate/applications', json={'jobId': job['id']}).status_code == 409


def test_partial_edit_preserves_omitted_listing_values_and_allows_reopening(app, people):
    owner = people['employer']
    job = jobs.create_job(owner, 'Engineer', 'Original description', [],
                          listing={'job_type': 'Internship', 'posting_status': 'Closed'})
    employer = app.test_client()
    assert login(employer, owner['email'], 'Employer').status_code == 200
    path = f'/api/employer/jobs/{job["id"]}'

    renamed = employer.post(path, json={'title': 'Updated Engineer'})
    assert renamed.status_code == 200
    assert jobs.job(owner, job['id']) == {**job, 'title': 'Updated Engineer'}

    reopened = employer.post(path, json={'status': 'Active'})
    assert reopened.status_code == 200
    assert jobs.job(owner, job['id']) == {**job, 'title': 'Updated Engineer', 'posting_status': 'Active'}


def test_derived_summary_of_long_description_can_be_sent_back_on_edit(app, people):
    client = app.test_client()
    login(client, 'north@example.test', 'Employer')
    details = '𐐨' * 301 + '\nSecond line'
    created = client.post('/api/employer/jobs', json={'title': 'Engineer', 'body': details})
    assert created.status_code == 201
    card = created.json['job']
    assert (card['type'], card['status']) == ('Full-time', 'Active')
    assert card['desc'] == '𐐨' * 300
    assert card['body'] == details

    saved = client.post(f'/api/employer/jobs/{card["id"]}', json={
        'title': 'Updated Engineer', 'desc': card['desc'], 'body': card['body'],
    })
    assert saved.status_code == 200
    assert saved.json['job']['title'] == 'Updated Engineer'
    assert saved.json['job']['body'] == details
