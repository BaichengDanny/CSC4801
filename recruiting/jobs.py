"""Job and application workflows with explicit ownership checks."""
from flask import current_app

from .accounts import require_owner, require_role, skills_for, text_value
from .db import get_db, transaction
from .errors import DomainError
from .matching import normalize_skills, score

STATUSES = ('Pending', 'Interviewing', 'Rejected', 'Accepted')
JOB_TYPES = ('Full-time', 'Part-time', 'Contract', 'Internship')
JOB_SUMMARY_LIMIT = 300
UNCHANGED = object()


def _job(job_id):
    row = get_db().execute(
        'SELECT j.*, c.name AS company_name, c.description AS company_description '
        'FROM jobs j JOIN companies c ON c.employer_id = j.employer_id WHERE j.id = ?', (job_id,)
    ).fetchone()
    if row is None:
        raise DomainError(404, 'Job not found.')
    result = dict(row)
    result['skills'] = [r['skill'] for r in get_db().execute(
        'SELECT skill FROM job_skills WHERE job_id = ? ORDER BY skill', (job_id,))]
    return result


def job(actor, job_id):
    if actor is None:
        raise DomainError(401, 'Please sign in to continue.')
    if actor['role'] not in ('Candidate', 'Employer'):
        raise DomainError(403, 'You do not have permission to do that.')
    result = _job(job_id)
    if actor['role'] == 'Employer':
        require_owner(actor, result['employer_id'])
    return result


def _job_values(title, description, skills):
    return (text_value(title, 'Job title', 150),
            text_value(description, 'Job description', 10000), normalize_skills(skills))


def _listing_values(listing):
    if 'summary' in listing and listing.get('summary') is not None and not isinstance(listing.get('summary'), str):
        raise DomainError(400, 'Job summary must be text.')
    if 'location' in listing and listing.get('location') is not None and not isinstance(listing.get('location'), str):
        raise DomainError(400, 'Location must be text.')
    summary = text_value(listing.get('summary') or '', 'Job summary', JOB_SUMMARY_LIMIT, required=False)
    location = text_value(listing.get('location') or '', 'Location', 120, required=False)
    job_type = listing.get('job_type')
    status = listing.get('posting_status')
    if job_type not in JOB_TYPES:
        raise DomainError(400, 'Choose a job type.')
    if status not in ('Active', 'Closed'):
        raise DomainError(400, 'Choose Active or Closed.')
    return summary.strip(), location.strip(), job_type, status


def create_job(actor, title, description, skills, *, listing=None):
    require_role(actor, 'Employer')
    title, description, skills = _job_values(title, description, skills)
    listing = listing or {}
    details = _listing_values({
        **listing,
        'job_type': listing.get('job_type') or 'Full-time',
        'posting_status': listing.get('posting_status') or 'Active',
    })
    with transaction() as db:
        job_id = db.execute(
            'INSERT INTO jobs(employer_id,title,description,created_at,summary,location,job_type,posting_status) '
            'VALUES (?,?,?,?,?,?,?,?)',
            (actor['id'], title, description, int(current_app.config['NOW']().timestamp()), *details)).lastrowid
        db.executemany('INSERT INTO job_skills VALUES (?,?)', [(job_id, s) for s in skills])
        return job(actor, job_id)


def update_job(actor, job_id, title=UNCHANGED, description=UNCHANGED, skills=UNCHANGED, *, listing=None):
    require_role(actor, 'Employer')
    with transaction() as db:
        current = job(actor, job_id)
        title = current['title'] if title is UNCHANGED else text_value(title, 'Job title', 150)
        description = (current['description'] if description is UNCHANGED
                       else text_value(description, 'Job description', 10000))
        details = _listing_values({**current, **(listing or {})})
        if skills is not UNCHANGED:
            skills = normalize_skills(skills)
            db.execute('DELETE FROM job_skills WHERE job_id = ?', (job_id,))
            db.executemany('INSERT INTO job_skills VALUES (?,?)', [(job_id, s) for s in skills])
        db.execute('UPDATE jobs SET title = ?, description = ?, summary = ?, location = ?, '
                   'job_type = ?, posting_status = ? WHERE id = ?', (title, description, *details, job_id))
        return job(actor, job_id)


def delete_job(actor, job_id):
    require_role(actor, 'Employer')
    with transaction() as db:
        job(actor, job_id)
        if (db.execute('SELECT 1 FROM applications WHERE job_id = ?', (job_id,)).fetchone()
                or db.execute('SELECT 1 FROM slots WHERE job_id = ?', (job_id,)).fetchone()):
            raise DomainError(409, 'Jobs with applications or interview slots cannot be deleted.')
        db.execute('DELETE FROM jobs WHERE id = ?', (job_id,))


def owned_jobs(actor):
    require_role(actor, 'Employer')
    results = []
    for row in get_db().execute('SELECT id FROM jobs WHERE employer_id = ? ORDER BY id DESC', (actor['id'],)):
        result = _job(row['id'])
        result['applicant_count'] = get_db().execute(
            'SELECT count(*) FROM applications WHERE job_id = ?', (row['id'],)).fetchone()[0]
        results.append(result)
    return results


def recommendations(actor, skills=None):
    require_role(actor, 'Candidate')
    skills = skills_for(actor['id']) if skills is None else normalize_skills(skills)
    applied = {r['job_id'] for r in get_db().execute('SELECT job_id FROM applications WHERE candidate_id = ?', (actor['id'],))}
    results = []
    for row in get_db().execute('SELECT id FROM jobs'):
        result = _job(row['id'])
        result.update(score=score(skills, result['skills']), applied=result['id'] in applied)
        results.append(result)
    return sorted(results, key=lambda j: (-j['score'], j['title'].lower(), j['id']))


def booking_for(application_id):
    row = get_db().execute(
        'SELECT b.*, s.starts_at, s.ends_at FROM bookings b '
        'JOIN slots s ON s.id = b.slot_id WHERE b.application_id = ?', (application_id,)).fetchone()
    if row is None:
        return None
    booking = dict(row)
    if booking.get('status_event_id') is None:
        booking.pop('status_event_id', None)
    return booking


def application_record(application_id):
    row = get_db().execute(
        'SELECT a.*, j.employer_id, j.title, c.name AS company_name, u.display_name, u.email '
        'FROM applications a JOIN jobs j ON j.id = a.job_id '
        'JOIN companies c ON c.employer_id = j.employer_id '
        'JOIN users u ON u.id = a.candidate_id WHERE a.id = ?', (application_id,)).fetchone()
    if row is None:
        raise DomainError(404, 'Application not found.')
    result = dict(row)
    result['booking'] = booking_for(application_id)
    result['history'] = [dict(r) for r in get_db().execute(
        'SELECT id, status, created_at FROM application_events WHERE application_id = ? ORDER BY created_at, id',
        (application_id,))]
    return result


def with_score(record):
    """Add the applicant's current match score for the record's job (FP-MATCH-1)."""
    record['skills'] = skills_for(record['candidate_id'])
    record['score'] = score(record['skills'], _job(record['job_id'])['skills'])
    return record


def application(actor, application_id):
    require_role(actor, 'Candidate')
    result = application_record(application_id)
    require_owner(actor, result['candidate_id'])
    return result


def applications(actor):
    require_role(actor, 'Candidate')
    return [application(actor, r['id']) for r in get_db().execute(
        'SELECT id FROM applications WHERE candidate_id = ? ORDER BY id DESC', (actor['id'],))]


def apply(actor, job_id):
    require_role(actor, 'Candidate')
    with transaction() as db:
        posting = job(actor, job_id)
        if posting['posting_status'] == 'Closed':
            raise DomainError(409, 'This job is closed to new applications.')
        if db.execute('SELECT 1 FROM applications WHERE candidate_id = ? AND job_id = ?', (actor['id'], job_id)).fetchone():
            raise DomainError(409, 'You have already applied to this job.')
        application_id = db.execute(
            'INSERT INTO applications(candidate_id,job_id,created_at) VALUES (?,?,?)',
            (actor['id'], job_id, int(current_app.config['NOW']().timestamp()))).lastrowid
    return application(actor, application_id)


def applicants(actor, job_id):
    require_role(actor, 'Employer')
    posting = job(actor, job_id)
    results = []
    for row in get_db().execute('SELECT id FROM applications WHERE job_id = ?', (job_id,)):
        result = application_record(row['id'])
        result['skills'] = skills_for(result['candidate_id'])
        result['score'] = score(result['skills'], posting['skills'])
        results.append(result)
    return sorted(results, key=lambda a: (-a['score'], a['display_name'].lower(), a['candidate_id']))


def ranked_applications(actor):
    """Rank only this employer's applications with the same per-job score logic."""
    require_role(actor, 'Employer')
    rows = [applicant for posting in owned_jobs(actor)
            for applicant in applicants(actor, posting['id'])]
    return sorted(rows, key=lambda a: (
        -a['score'], a['display_name'].lower(), a['candidate_id'], a['id']))


def set_status(actor, application_id, status, *, expected_status=UNCHANGED):
    require_role(actor, 'Employer')
    with transaction() as db:
        result = application_record(application_id)
        require_owner(actor, result['employer_id'])
        if status not in STATUSES:
            raise DomainError(400, 'Choose a valid application status.')
        if expected_status is not UNCHANGED:
            if expected_status not in STATUSES:
                raise DomainError(400, 'Choose a valid expected application status.')
            if expected_status != result['status']:
                raise DomainError(409, 'That application status was already changed.')
        if status != result['status']:
            db.execute('UPDATE applications SET status = ? WHERE id = ?', (status, application_id))
            db.execute('INSERT INTO application_events(application_id, status, created_at) VALUES (?,?,?)',
                       (application_id, status, int(current_app.config['NOW']().timestamp())))
    return with_score(application_record(application_id))
