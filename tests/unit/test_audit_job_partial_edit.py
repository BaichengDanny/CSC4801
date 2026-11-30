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
