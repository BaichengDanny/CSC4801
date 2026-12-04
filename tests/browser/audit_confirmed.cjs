/* Browser regressions for confirmed course audit findings. */
const assert = require('node:assert/strict');
const { spawn } = require('node:child_process');
const { once } = require('node:events');
const { mkdtemp, rm, writeFile } = require('node:fs/promises');
const os = require('node:os');
const path = require('node:path');
const { createInterface } = require('node:readline');
const { after, before, test } = require('node:test');
const { chromium } = require('playwright');
const { postWithCsrf } = require('./session.cjs');

const initialTime = '2030-01-02T17:00:00+00:00';
const startTime = '2030-01-03T18:00:00Z';
const nextTime = '2030-01-03T19:00:00Z';
let temporary, clock, server, base, browser, accountNumber = 0;

before(async () => {
  temporary = await mkdtemp(path.join(os.tmpdir(), 'matchwork-audit-'));
  clock = path.join(temporary, 'clock');
  await writeFile(clock, initialTime);
  // The clock and database live in the test directory. The app exposes no test routes.
  server = spawn(process.env.QA_PYTHON || 'python', ['-c', `
from datetime import datetime
import logging
from pathlib import Path
import sys

from werkzeug.serving import make_server
from recruiting import create_app
from recruiting.db import migrate

app = create_app({
    'DATABASE': sys.argv[1],
    'SECRET_KEY': 'isolated-browser-test',
    'NOW': lambda: datetime.fromisoformat(Path(sys.argv[2]).read_text()),
})
with app.app_context():
    migrate()
logging.getLogger('werkzeug').setLevel(logging.WARNING)
server = make_server('127.0.0.1', 0, app, threaded=True)
print(f'http://127.0.0.1:{server.server_port}', flush=True)
server.serve_forever()
`, path.join(temporary, 'audit.sqlite3'), clock], {
    cwd: path.join(__dirname, '..', '..'), stdio: ['ignore', 'pipe', 'inherit']
  });
  const lines = createInterface({ input: server.stdout });
  [base] = await Promise.race([
    once(lines, 'line'),
    once(server, 'exit').then(([code]) => { throw new Error('Test server exited: ' + code); })
  ]);
  browser = await chromium.launch({ executablePath: process.env.QA_BROWSER });
}, { timeout: 20000 });

after(async () => {
  await browser?.close();
  if (server && server.exitCode === null && server.signalCode === null && server.pid) {
    const exited = once(server, 'exit');
    server.kill();
    await exited;
  }
  if (temporary) await rm(temporary, { recursive: true, force: true });
});

async function post(context, route, data, status = 200) {
  const response = await postWithCsrf(context, base, route, data);
  assert.equal(response.status(), status, await response.text());
  return response.json();
}

async function account(t, role, name) {
  const context = await browser.newContext({ reducedMotion: 'reduce' });
  t.after(() => context.close());
  await context.route('**/*', route =>
    new URL(route.request().url()).origin === base ? route.continue() : route.abort());
  await post(context, '/api/auth/register', {
    email: `audit-${++accountNumber}@example.test`, password: 'DemoPass123!', role, name
  }, 201);
  return context;
}

async function pageAt(context, target) {
  const page = await context.newPage();
  await page.goto(base + target);
  assert.equal(page.url(), base + target);
  await page.locator('#mw-ready').waitFor({ state: 'attached', timeout: 5000 });
  return page;
}

async function createJob(employer, data = {}) {
  return (await post(employer, '/api/employer/jobs', { title: 'Audit engineer', body: 'Job details', ...data }, 201)).job;
}

async function apply(candidate, job) {
  return (await post(candidate, '/api/candidate/applications', { jobId: job.id }, 201)).application;
}

function setStatus(employer, application, status = 'Interviewing') {
  return post(employer, `/api/employer/applications/${application.id}/status`, { status });
}

async function createSlot(employer, start = startTime) {
  const end = new Date(Date.parse(start) + 30 * 60000).toISOString();
  return (await post(employer, '/api/employer/slots', { start, end }, 201)).slot;
}

async function submit(page, route, selector, status = 200) {
  const [response] = await Promise.all([
    page.waitForResponse(r => r.url() === base + route && r.request().method() === 'POST', { timeout: 5000 }),
    page.locator(selector).click()
  ]);
  assert.equal(response.status(), status, await response.text());
  return response.json();
}

test('#13 employer interviews reflects bookings on polling and on focus', async t => {
  const employer = await account(t, 'Employer', 'Employer One');
  const candidate = await account(t, 'Candidate', 'First Candidate');
  const other = await account(t, 'Candidate', 'Second Candidate');
  const job = await createJob(employer);
  const first = await apply(candidate, job), second = await apply(other, job);
  await setStatus(employer, first);
  await setStatus(employer, second);
  const s1 = await createSlot(employer), s2 = await createSlot(employer, nextTime);
  const page = await pageAt(employer, '/recruiter/interviews?day=2030-01-03');
  await page.locator(`#times [data-slot="${s1.id}"]`).waitFor();
  await post(candidate, `/api/candidate/applications/${first.id}/book`, { slotId: s1.id });
  await page.locator('#ivs').getByText('First Candidate').waitFor({ timeout: 8000 });
  assert.equal(await page.locator(`#times [data-slot="${s1.id}"]`).count(), 0);

  await post(other, `/api/candidate/applications/${second.id}/book`, { slotId: s2.id });
  await page.evaluate(() => window.dispatchEvent(new Event('focus')));
  await page.locator('#ivs').getByText('Second Candidate').waitFor({ timeout: 2000 });
  assert.equal(await page.locator('#times .booked').count(), 2);
});

test('#14 remove an expired unbooked slot from a past date, then delete its job', async t => {
  await writeFile(clock, '2030-01-04T06:00:00+00:00');
  try {
    const employer = await account(t, 'Employer', 'Employer Two');
    const job = await createJob(employer);
    const slot = await createSlot(employer, '2030-01-04T07:00:00Z');
    await writeFile(clock, '2030-01-04T08:30:00+00:00');
    const page = await pageAt(employer, '/recruiter/interviews');
    await page.getByRole('button', { name: /January 3, 2030, 0 open, 0 booked, 1 expired/ }).click({ timeout: 3000 });
    const slotButton = `#times button[data-slot="${slot.id}"]`;
    assert.match(await page.locator(slotButton).innerText(), /Expired/);
    const result = await submit(page, `/api/employer/slots/${slot.id}/delete`, slotButton);
    assert.ok(result.ok);
    assert.equal(await page.locator(slotButton).count(), 0);
    await page.goto(base + '/recruiter/jobs?id=' + job.id);
    await page.locator('[data-act="delete"]').click();
    await submit(page, `/api/employer/jobs/${job.id}/delete`, '[data-act="confirm-delete"]');
  } finally {
    await writeFile(clock, initialTime);
  }
});

test('#15 booking one card clears that slot from the other card and allows a new selection', async t => {
  const employer = await account(t, 'Employer', 'Employer Three');
  const candidate = await account(t, 'Candidate', 'Booking Candidate');
  const first = await apply(candidate, await createJob(employer, { title: 'First application' }));
  const second = await apply(candidate, await createJob(employer, { title: 'Second application' }));
  await setStatus(employer, first);
  await setStatus(employer, second);
  const s1 = await createSlot(employer), s2 = await createSlot(employer, nextTime);
  const page = await pageAt(candidate, '/candidate/interviews');
  for (const app of [first, second]) {
    await page.locator(`#book-${app.id} label[data-slot="${s1.id}"]`).click();
  }
  await submit(page, `/api/candidate/applications/${first.id}/book`, `[data-confirm="${first.id}"]`);
  const otherCard = page.locator(`#book-${second.id}`);
  await otherCard.getByText('No time selected yet').waitFor({ timeout: 3000 });
  assert.equal(await otherCard.locator('input:checked').count(), 0);
  assert.ok(await otherCard.getByRole('button', { name: 'Confirm booking' }).isDisabled());
  await otherCard.locator(`label[data-slot="${s2.id}"]`).click();
  await submit(page, `/api/candidate/applications/${second.id}/book`, `[data-confirm="${second.id}"]`);
});

async function openJobEditor(employer, job) {
  const page = await pageAt(employer, '/recruiter/jobs?id=' + job.id);
  await page.locator('[data-act="edit"]').click();
  return page;
}

test('#17 a job edit can clear optional Details and retain its Summary', async t => {
  const employer = await account(t, 'Employer', 'Employer Four');
  const summary = 'The description can consist of the summary alone.';
  const job = await createJob(employer, { desc: summary, body: 'Old details' });
  const page = await openJobEditor(employer, job);
  await page.locator('#fBody').fill('  ');
  const { job: saved } = await submit(page, '/api/employer/jobs/' + job.id, '#saveJob');
  assert.equal(saved.desc, summary);
  assert.equal(saved.body, summary);
});

test('#18 title-only edits preserve long descriptions on jobs created without summaries', async t => {
  const employer = await account(t, 'Employer', 'Employer Five');
  const description = 'x'.repeat(301);
  const job = await createJob(employer, { body: description });
  const page = await openJobEditor(employer, job);
  await page.locator('#fTitle').fill('Edited title');
  const { job: saved } = await submit(page, '/api/employer/jobs/' + job.id, '#saveJob');
  assert.equal(saved.title, 'Edited title');
  assert.equal(saved.desc, description.slice(0, 300));
  assert.equal(saved.body, description);
});

async function paste(page, selector, text) {
  const field = page.locator(selector);
  await field.fill('');
  await field.focus();
  await page.keyboard.insertText(text);
  const inserted = await field.inputValue();
  assert.equal(inserted.length, text.length, 'Text entry was truncated');
  assert.equal(inserted, text);
}

test('#19 a skill at the 80-character boundary is saved and matches the job', async t => {
  const employer = await account(t, 'Employer', 'Employer Six');
  const candidate = await account(t, 'Candidate', 'Skill Candidate');
  const skill = '𐐨'.repeat(80);
  const job = await createJob(employer, { skills: [skill] });
  const page = await pageAt(candidate, '/candidate/profile');
  await paste(page, '#skillInput', skill);
  await page.locator('#skillInput').press('Enter');
  const result = await submit(page, '/api/candidate/profile', '#skSave');
  assert.deepEqual(result.profile.skills, [skill]);
  assert.equal(result.snapshot.jobs.find(j => j.id === job.id).score, 100);
});

test('#20 resume and job Details persist at their full documented limits', async t => {
  const employer = await account(t, 'Employer', 'Employer Seven');
  const candidate = await account(t, 'Candidate', 'Resume Candidate');
  const resume = '🙂'.repeat(50000), details = '🙂'.repeat(10000);
  const profile = await pageAt(candidate, '/candidate/profile');
  await profile.locator('#editResume').click();
  await paste(profile, '#resumeInput', resume);
  assert.equal(await profile.locator('#taCount').textContent(), '50,000 / 50,000');
  const saved = await submit(profile, '/api/candidate/profile', '#saveResume');
  assert.equal(saved.profile.resume, resume);

  const job = await createJob(employer, { desc: 'Long description boundary' });
  const page = await openJobEditor(employer, job);
  await paste(page, '#fBody', details);
  const result = await submit(page, '/api/employer/jobs/' + job.id, '#saveJob');
  assert.equal(result.job.body, details);
});

test('#22 an open candidate dashboard refreshes counts, booking badge, and visible progress', async t => {
  const employer = await account(t, 'Employer', 'Employer Eight');
  const candidate = await account(t, 'Candidate', 'Dashboard Candidate');
  const application = await apply(candidate, await createJob(employer));
  const page = await pageAt(candidate, '/candidate/dashboard');
  const counts = page.locator('.stat-num[data-count]');
  assert.deepEqual(await counts.allTextContents(), ['1', '0', '0', '0']);
  assert.equal(await page.locator('#ringNum').textContent(), '0%');
  await setStatus(employer, application);
  await post(candidate, '/api/candidate/profile', { skills: ['Python', 'SQL', 'Rust'] });
  await page.evaluate(() => window.dispatchEvent(new Event('focus')));
  await page.locator('#ringNum', { hasText: '25%' }).waitFor({ timeout: 3000 });
  assert.deepEqual(await counts.allTextContents(), ['1', '1', '0', '0']);
  assert.equal(await page.locator('#bookBadge').textContent(), '1');
  assert.ok(await page.locator('#bookBadge').evaluate(el => el.classList.contains('show')));
  assert.match(await page.locator('#ringProgress').evaluate(el => el.style.strokeDasharray), /^72\.3/);
  assert.equal(await page.locator('#ringProgress').evaluate(el => el.closest('svg').getAttribute('aria-label')),
    'Profile 25% complete');

  const slot = await createSlot(employer);
  await post(candidate, `/api/candidate/applications/${application.id}/book`, { slotId: slot.id });
  await setStatus(employer, application, 'Accepted');
  await apply(candidate, await createJob(employer, { title: 'Second dashboard application' }));
  await page.evaluate(() => window.dispatchEvent(new Event('focus')));
  assert.deepEqual(await counts.allTextContents(), ['2', '0', '1', '0']);
  assert.equal(await page.locator('#bookBadge').textContent(), '0');
  assert.ok(await page.locator('#bookBadge').evaluate(el => !el.classList.contains('show')));
});

test('#26 sign-in and registration do not show placeholder legal agreements', async t => {
  const context = await browser.newContext();
  t.after(() => context.close());
  await context.route('**/*', route =>
    new URL(route.request().url()).origin === base ? route.continue() : route.abort());
  const page = await context.newPage();
  await page.goto(base + '/sign-in#candidate');
  const submitLabel = page.locator('#submit-label');
  for (const mode of [/sign in/i, /create/i]) {
    assert.match(await submitLabel.innerText(), mode);
    assert.equal(await page.getByText(/you agree to our/i).count(), 0);
    assert.equal(await page.getByRole('link', { name: /terms of service|privacy policy/i }).count(), 0);
    await page.locator('#signup-link').click();
  }
  assert.match(await submitLabel.innerText(), /sign in/i);
});

async function pauseEmployerRefresh(context) {
  // Keep the UI snapshot stale until the delete response arrives. The server and
  // candidate actions still run normally; this removes the timing race with polling.
  await context.addInitScript(() => {
    const setInterval = window.setInterval.bind(window);
    window.setInterval = (callback, delay, ...args) =>
      delay === 5000 ? 0 : setInterval(callback, delay, ...args);
    window.addEventListener('focus', event => event.stopImmediatePropagation(), true);
  });
}

test('#31 My Jobs shows the application that prevented deletion', async t => {
  const employer = await account(t, 'Employer', 'Conflict Employer');
  const candidate = await account(t, 'Candidate', 'New Applicant');
  const job = await createJob(employer);
  await pauseEmployerRefresh(employer);
  const page = await pageAt(employer, '/recruiter/jobs?id=' + job.id);
  await page.locator('[data-act="delete"]').click();
  assert.match(await page.locator('#confirmSlot').innerText(), /no applicants or interview slots/);
  await apply(candidate, job);

  await submit(page, '/api/employer/jobs/' + job.id + '/delete', '[data-act="confirm-delete"]', 409);
  const confirmation = page.locator('#confirmSlot');
  await confirmation.getByText('It still has 1 application.', { exact: false }).waitFor({ timeout: 2000 });
  assert.equal(await confirmation.locator('[data-act="confirm-delete"]').count(), 0);
  assert.ok(await confirmation.getByRole('button', { name: 'Close posting' }).isVisible());
  assert.match(await page.locator('.facts-line').innerText(), /1 applicant\b/);
});

test('#31 Interviews shows a booked slot immediately after a deletion conflict', async t => {
  const employer = await account(t, 'Employer', 'Calendar Conflict Employer');
  const candidate = await account(t, 'Candidate', 'Calendar Conflict Candidate');
  const application = await apply(candidate, await createJob(employer));
  await setStatus(employer, application);
  const slot = await createSlot(employer);
  await pauseEmployerRefresh(employer);
  const page = await pageAt(employer, '/recruiter/interviews?day=2030-01-03');
  const slotButton = `#times [data-slot="${slot.id}"]`;
  await page.locator(slotButton).waitFor();
  await post(candidate, '/api/candidate/applications/' + application.id + '/book', { slotId: slot.id });

  await submit(page, '/api/employer/slots/' + slot.id + '/delete', slotButton, 409);
  await page.locator('#ivs').getByText('Calendar Conflict Candidate').waitFor({ timeout: 2000 });
  assert.equal(await page.locator(slotButton).count(), 0);
  assert.equal(await page.locator('#times .booked').count(), 1);
});

test('#33 job, candidate and company forms save their documented field limits', async t => {
  const employer = await account(t, 'Employer', 'Field Limits Employer');
  const candidate = await account(t, 'Candidate', 'Field Limits Candidate');
  const jobPage = await pageAt(employer, '/recruiter/jobs?new=1');
  const title = '𐐨'.repeat(150), jobLocation = 'l'.repeat(120);
  await paste(jobPage, '#fTitle', title);
  await paste(jobPage, '#fLoc', jobLocation);
  await jobPage.locator('#fDesc').fill('Job summary');
  const { job } = await submit(jobPage, '/api/employer/jobs', '#saveJob', 201);
  assert.equal(job.title, title);
  assert.equal(job.location, jobLocation);

  const profilePage = await pageAt(candidate, '/candidate/profile');
  await profilePage.locator('#editBasics').click();
  const name = '𐐨'.repeat(100), location = 'p'.repeat(120), headline = '𐐨'.repeat(160);
  await paste(profilePage, '#fName', name);
  await paste(profilePage, '#fLoc', location);
  await paste(profilePage, '#fHead', headline);
  const { profile } = await submit(profilePage, '/api/candidate/profile', '#basicsForm button[type=submit]');
  assert.equal(profile.name, name);
  assert.equal(profile.location, location);
  assert.equal(profile.headline, headline);

  const companyPage = await pageAt(employer, '/recruiter/company?edit=1');
  const companyName = '𐐨'.repeat(100), industry = 'i'.repeat(80), headquarters = 'h'.repeat(120);
  const sitePrefix = 'example.test/';
  const website = sitePrefix + 'w'.repeat(200 - sitePrefix.length);
  await paste(companyPage, '#fName', companyName);
  await paste(companyPage, '#fIndustry', industry);
  await paste(companyPage, '#fLoc', headquarters);
  await paste(companyPage, '#fWeb', website);
  await companyPage.locator('#fAbout').fill('Company description');
  const { company } = await submit(companyPage, '/api/employer/company', '#form button[type=submit]');
  assert.equal(company.name, companyName);
  assert.equal(company.industry, industry);
  assert.equal(company.location, headquarters);
  assert.equal(company.website, website);
});

test('#66 sign-in name and company accept 100 Unicode code points', async t => {
  const page = await (await browser.newContext({ reducedMotion: 'reduce' })).newPage();
  t.after(() => page.context().close());
  await page.route('**/*', route =>
    new URL(route.request().url()).origin === base ? route.continue() : route.abort());
  const sample = '𐐨'.repeat(100);
  await page.goto(base + '/sign-in#signup');
  await page.locator('#name').waitFor({ state: 'visible' });
  assert.equal(await page.locator('#name').getAttribute('maxlength'), null);
  assert.equal(await page.locator('#company').getAttribute('maxlength'), null);
  await page.locator('#name').click();
  await page.keyboard.insertText(sample + 'x');
  assert.equal(await page.locator('#name').evaluate(el => Array.from(el.value).length), 101);
  await page.locator('#name').fill(sample);
  assert.equal(await page.locator('#name').evaluate(el => Array.from(el.value).length), 100);
  const registered = await page.evaluate(async ({ email, password, name }) => {
    const csrf = await (await fetch('/api/auth/csrf', { credentials: 'same-origin' })).json();
    const response = await fetch('/api/auth/register', {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf.csrfToken },
      body: JSON.stringify({ email, password, role: 'Candidate', name }),
    });
    return { status: response.status, body: await response.json() };
  }, { email: `limits66-${Date.now()}@example.test`, password: 'DemoPass123!', name: sample });
  assert.equal(registered.status, 201);
  assert.equal(registered.body.name, sample);
});

test('#62 an 80-character skill keeps its Remove control hittable', async t => {
  const candidate = await account(t, 'Candidate', 'Long Skill Candidate');
  const skill = 'k'.repeat(80);
  await post(candidate, '/api/candidate/profile', { name: 'Long Skill Candidate', skills: ['python', skill] });
  const page = await pageAt(candidate, '/candidate/profile');
  await page.setViewportSize({ width: 1280, height: 800 });
  const desktop = await page.evaluate(() => {
    const chip = [...document.querySelectorAll('#skillBox .sk')]
      .find(node => (node.querySelector('.sk-label')?.textContent || '').length >= 80);
    const btn = chip.querySelector('button');
    const box = document.querySelector('#skillBox').getBoundingClientRect();
    const r = btn.getBoundingClientRect();
    const cx = r.left + r.width / 2;
    const cy = r.top + r.height / 2;
    const top = document.elementFromPoint(cx, cy);
    return {
      outside: cx > box.right || r.right > box.right + 1,
      hittable: !!(top && (top === btn || btn.contains(top))),
    };
  });
  assert.equal(desktop.outside, false);
  assert.equal(desktop.hittable, true);

  await page.setViewportSize({ width: 390, height: 844 });
  const phone = await page.evaluate(() => {
    const chip = [...document.querySelectorAll('#skillBox .sk')]
      .find(node => (node.querySelector('.sk-label')?.textContent || '').length >= 80);
    const btn = chip.querySelector('button');
    const r = btn.getBoundingClientRect();
    const cx = r.left + r.width / 2;
    const cy = r.top + r.height / 2;
    const top = document.elementFromPoint(cx, cy);
    return {
      offscreen: cx > window.innerWidth || cx < 0,
      hittable: !!(top && (top === btn || btn.contains(top))),
    };
  });
  assert.equal(phone.offscreen, false);
  assert.equal(phone.hittable, true);
});

test('#64 same-day future booking keeps the green calendar marker', async t => {
  const employer = await account(t, 'Employer', 'Calendar Marker Employer');
  const candidate = await account(t, 'Candidate', 'Calendar Marker Candidate');
  const first = await createJob(employer, { title: 'Marker A' });
  const second = await createJob(employer, { title: 'Marker B' });
  const appA = await apply(candidate, first);
  const appB = await apply(candidate, second);
  await setStatus(employer, appA);
  await setStatus(employer, appB);
  const near = await createSlot(employer, '2030-01-02T17:00:30Z');
  const later = await createSlot(employer, '2030-01-02T19:00:00Z');
  await post(candidate, `/api/candidate/applications/${appA.id}/book`, { slotId: near.id });
  await post(candidate, `/api/candidate/applications/${appB.id}/book`, { slotId: later.id });
  await writeFile(clock, '2030-01-02T17:01:00+00:00');
  const page = await pageAt(candidate, '/candidate/interviews');
  const marker = await page.evaluate(() => {
    const today = [...document.querySelectorAll('#cal .c')].find(node => node.classList.contains('today'));
    return {
      hasIv: !!today?.classList.contains('iv'),
      hasIvpast: !!today?.classList.contains('ivpast'),
      upcoming: document.querySelectorAll('[aria-labelledby="up-title"] .ivr').length,
      past: document.querySelectorAll('[aria-labelledby="past-title"] .ivr').length,
    };
  });
  assert.equal(marker.upcoming, 1);
  assert.equal(marker.past, 1);
  assert.equal(marker.hasIv, true);
  assert.equal(marker.hasIvpast, false);
});

test('#69 stale Undo does not overwrite a later status decision', async t => {
  const employerA = await account(t, 'Employer', 'Undo Gate Employer');
  const employerB = await browser.newContext({ reducedMotion: 'reduce' });
  t.after(() => employerB.close());
  await employerB.route('**/*', route =>
    new URL(route.request().url()).origin === base ? route.continue() : route.abort());
  const me = await (await employerA.request.get(base + '/api/auth/me')).json();
  await post(employerB, '/api/auth/login', {
    email: me.email, password: 'DemoPass123!', role: 'Employer',
  });
  const candidate = await account(t, 'Candidate', 'Undo Gate Candidate');
  const job = await createJob(employerA, { title: 'Undo Gate Job' });
  const application = await apply(candidate, job);
  const page = await pageAt(employerA, `/recruiter/applicants?job=${job.id}#${application.id}`);
  await page.locator(`.lrow[data-app="${application.id}"]`).first().click().catch(() => {});
  await page.locator('.status-grid button[data-v="Interviewing"]').click();
  await page.locator('.toast-wrap .toast.show button').waitFor({ state: 'visible' });
  await post(employerB, `/api/employer/applications/${application.id}/status`, { status: 'Accepted' });
  await page.locator('.toast-wrap .toast.show button').click();
  await page.locator('.toast-wrap .toast.show .toast-msg').waitFor({ state: 'visible' });
  const boot = await (await employerB.request.get(base + '/api/employer/bootstrap')).json();
  const row = boot.state.applications.find(item => String(item.id) === String(application.id));
  assert.equal(row.status, 'Accepted');
  assert.match(await page.locator('.toast-wrap .toast-msg').textContent(), /already changed/i);
});

async function clickLogout(page) {
  const [response] = await Promise.all([
    page.waitForResponse(r => r.url() === base + '/api/auth/logout' && r.request().method() === 'POST',
      { timeout: 5000 }),
    page.locator('a.logout').click()
  ]);
  return response.status();
}

for (const [role, portal] of [['Candidate', 'candidate'], ['Employer', 'recruiter']]) {
  test(`#36 ${role} logout revokes the session after sign-in in another tab`, async t => {
    const context = await account(t, role, `${role} Logout Test`);
    const dashboard = `/${portal}/dashboard`;
    const signIn = `/sign-in#${portal}`;
    const original = await pageAt(context, dashboard);
    const before = await (await context.request.get(base + '/api/auth/me')).json();

    const second = await context.newPage();
    await second.goto(base + signIn);
    await second.locator('#email').fill(before.email);
    await second.locator('#password').fill('DemoPass123!');
    await submit(second, '/api/auth/login', '#submit-btn');
    await second.waitForURL(base + dashboard);
    const afterSignIn = await (await context.request.get(base + '/api/auth/me')).json();
    assert.notEqual(afterSignIn.csrfToken, before.csrfToken);

    assert.equal(await clickLogout(original), 200);
    await original.waitForURL(base + signIn);
    assert.equal((await context.request.get(base + '/api/auth/me')).status(), 401);
  });
}

test('#36 a refused logout shows the error and keeps the portal open', async t => {
  const context = await account(t, 'Candidate', 'Candidate Logout Failure');
  const dashboard = '/candidate/dashboard';
  const page = await pageAt(context, dashboard);
  const message = 'Your form expired. Reload the page and try again.';
  await page.route(base + '/api/auth/logout', route => route.continue({
    headers: { ...route.request().headers(), 'x-csrf-token': 'stale-test-token' }
  }));

  assert.equal(await clickLogout(page), 403);
  const toast = page.locator('.toast-msg');
  assert.equal(await toast.textContent({ timeout: 2500 }), message);
  assert.ok(await toast.isVisible());
  assert.equal(page.url(), base + dashboard);
  assert.equal((await context.request.get(base + '/api/auth/me')).status(), 200);
});

test('#37 reopening and saving a resume preserves its leading line breaks', async t => {
  const context = await account(t, 'Candidate', 'Resume Line Breaks Candidate');
  const me = await (await context.request.get(base + '/api/auth/me')).json();
  const resumeUrl = `${base}/api/candidate/${me.id}/resume`;
  const readResume = async () => {
    const response = await context.request.get(resumeUrl);
    assert.equal(response.status(), 200);
    return (await response.json()).resume;
  };
  const page = await pageAt(context, '/candidate/profile');
  const input = page.locator('#resumeInput');
  const resume = '\n\nExperience\nResearch & development\n';

  await page.locator('#editResume').click();
  await input.fill(resume);
  await submit(page, '/api/candidate/profile', '#saveResume');
  assert.equal(await readResume(), resume);

  for (let attempt = 0; attempt < 2; attempt++) {
    await page.locator('#editResume').click();
    assert.equal(await input.inputValue(), resume);
    await submit(page, '/api/candidate/profile', '#saveResume');
    assert.equal(await readResume(), resume);
  }
});

test('#40/#47 company profile saves descriptions up to the documented 10,000 limit', async t => {
  const employer = await account(t, 'Employer', 'Long About Employer');
  const page = await pageAt(employer, '/recruiter/company?edit=1');
  const about = 'A'.repeat(1000);
  await page.locator('#fAbout').fill(about);
  assert.match(await page.locator('#count').textContent(), /1,000 \/ 10,000/);
  const { company } = await submit(page, '/api/employer/company', '#form button[type=submit]');
  assert.equal(company.about, about);
});

test('#38 editing a catalog company size keeps the seeded bucket selected', async t => {
  const employer = await account(t, 'Employer', 'Size Bucket Employer');
  await post(employer, '/api/employer/company', {
    name: 'Size Bucket Employer',
    about: 'Preserves catalog sizes.',
    industry: 'Software',
    size: '201–500 employees',
  });
  const page = await pageAt(employer, '/recruiter/company?edit=1');
  assert.equal(await page.locator('#fSize').inputValue(), '201–500 employees');
  const { company } = await submit(page, '/api/employer/company', '#form button[type=submit]');
  assert.equal(company.size, '201–500 employees');
});

function watchLeave(page, accept) {
  const dialogs = [];
  let loggedOut = false;
  page.on('dialog', async dialog => {
    dialogs.push(dialog.type());
    await (accept ? dialog.accept() : dialog.dismiss());
  });
  page.on('request', request => {
    if (request.url() === base + '/api/auth/logout' && request.method() === 'POST') loggedOut = true;
  });
  return { dialogs, loggedOut: () => loggedOut };
}

test('#77 cancelling Log Out keeps the session and the unsaved skill', async t => {
  const context = await account(t, 'Candidate', 'Logout Draft Candidate');
  const page = await pageAt(context, '/candidate/profile');
  const leave = watchLeave(page, false);
  await page.locator('#skillInput').fill('sql');
  await page.locator('#skillInput').press('Enter');
  await page.locator('#skillBox').getByText('sql', { exact: true }).waitFor();
  await page.locator('a.logout').click();
  assert.deepEqual(leave.dialogs, ['confirm']);
  assert.equal(leave.loggedOut(), false);
  assert.equal(page.url(), base + '/candidate/profile');
  assert.equal((await context.request.get(base + '/api/auth/me')).status(), 200);
  const saved = await submit(page, '/api/candidate/profile', '#skSave');
  assert.deepEqual(saved.profile.skills, ['sql']);
});

test('#77 confirming Log Out still signs the candidate out', async t => {
  const context = await account(t, 'Candidate', 'Logout Confirm Candidate');
  const page = await pageAt(context, '/candidate/profile');
  const leave = watchLeave(page, true);
  await page.locator('#skillInput').fill('sql');
  await page.locator('#skillInput').press('Enter');
  await page.locator('#skillBox').getByText('sql', { exact: true }).waitFor();
  await Promise.all([
    page.waitForURL(base + '/sign-in#candidate'),
    page.locator('a.logout').click(),
  ]);
  assert.deepEqual(leave.dialogs, ['confirm']);
  assert.equal(leave.loggedOut(), true);
  assert.equal((await context.request.get(base + '/api/auth/me')).status(), 401);
});

test('#77 cancelling Log Out keeps an unsaved job and the employer session', async t => {
  const context = await account(t, 'Employer', 'Logout Draft Employer');
  const page = await pageAt(context, '/recruiter/jobs?new=1');
  const leave = watchLeave(page, false);
  await page.locator('#fTitle').fill('Unsaved Draft Role');
  await page.locator('a.logout').click();
  assert.deepEqual(leave.dialogs, ['confirm']);
  assert.equal(leave.loggedOut(), false);
  assert.equal(await page.locator('#fTitle').inputValue(), 'Unsaved Draft Role');
  assert.equal((await context.request.get(base + '/api/auth/me')).status(), 200);
  const boot = await (await context.request.get(base + '/api/employer/bootstrap')).json();
  assert.equal(boot.state.jobs.length, 0);
});
