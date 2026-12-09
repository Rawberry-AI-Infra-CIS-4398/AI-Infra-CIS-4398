import { execFileSync } from 'node:child_process';
import { randomUUID } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { expect, test } from '@playwright/test';
import { readChatResult } from '../sse.js';

test.use({
  baseURL: `http://127.0.0.1:${process.env.RAWBERRY_DEMO_PORT || '8000'}`,
  storageState: { cookies: [], origins: [] },
});

async function execute(page, method, path, { user, id, body, files, domain, status = 200, scores, claim, support } = {}) {
  const operation = page.locator(`.opblock-${method.toLowerCase()}`).filter({
    has: page.locator(`.opblock-summary-path[data-path="${path}"]`),
  });
  const summary = operation.locator('.opblock-summary-control');
  await summary.click();
  const tryIt = operation.getByRole('button', { name: 'Try it out', exact: true });
  const executeButton = operation.getByRole('button', { name: 'Execute', exact: true });
  await expect(tryIt.or(executeButton)).toBeVisible();
  if (await tryIt.isVisible()) await tryIt.click();
  if (user) await operation.locator('tr[data-param-name="X-User-ID"] input').fill(user);
  if (id) await operation.locator('tr[data-param-name="conversation_id"] input').fill(id);
  if (body) await operation.locator('textarea.body-param__text').fill(JSON.stringify(body));
  if (domain) {
    await operation.locator('select').filter({ has: page.locator('option[value="education"]') }).selectOption(domain);
  }
  if (files) {
    if (path !== '/upload') {
      await operation.locator('tr[data-param-name="X-Developer-Key"] input').fill('test-upload-key');
    }
    for (const [index, file] of files.entries()) {
      if (index > 0) await operation.getByRole('button', { name: 'Add string item', exact: true }).click();
      await operation.locator('input[type="file"]').nth(index).setInputFiles(file);
    }
  }

  const requestPath = id ? path.replace('{conversation_id}', id) : path;
  const [response] = await Promise.all([
    page.waitForResponse((res) => new URL(res.url()).pathname === requestPath && res.request().method() === method),
    executeButton.click(),
  ]);
  expect(response.status(), `${method} ${path}`).toBe(status);
  await expect(operation.locator('.live-responses-table .response-col_status').last()).toHaveText(new RegExp(`^${status}\\b`));
  if (scores) await expect(operation.locator('.rawberry-chat-summary > p')).toHaveText(scores);
  if (support) {
    await expect(operation.locator('.rawberry-chat-summary > p').nth(1)).toHaveText(support.label);
    await expect(operation.locator('.rawberry-claims cite')).toHaveText(support.citations);
  }
  if (claim) {
    const item = operation.locator('.rawberry-claims > li').first();
    await expect(item.locator('p').first()).toHaveText(claim.text);
    await expect(item.locator('.rawberry-claim-reason')).toHaveText('Supported by the quoted passage.');
    await expect(item.locator('blockquote')).toHaveText(claim.quote);
    await expect(item.locator('cite')).toHaveText(claim.filename);
  }
  await summary.click();
  return method === 'POST' && path === '/chat'
    ? readChatResult(response)
    : response.json();
}

test('Swagger uploads all three personal PDFs and lists their returned IDs', async ({ page }) => {
  const user = `swagger-bulk-${randomUUID()}`;
  const samples = JSON.parse(execFileSync(process.env.RAWBERRY_PYTHON || 'python', ['-B', '-c', `
import base64
import json
from pdf_samples import make_pdf
print(json.dumps([base64.b64encode(make_pdf(text)).decode() for text in [
    'Saratoga registry code MAPLE-188.', 'Yorktown registry code BIRCH-189.', 'Boston registry code OAK-190.'
]]))
`], { cwd: fileURLToPath(new URL('../../../rawberry-api/tests/', import.meta.url)), encoding: 'utf8' }));
  const names = ['first.pdf', 'second.pdf', 'third.pdf'];
  await page.goto('/docs');
  const uploaded = await execute(page, 'POST', '/upload', {
    user, domain: 'education', status: 201,
    files: samples.map((sample, index) => ({
      name: names[index], mimeType: 'application/pdf', buffer: Buffer.from(sample, 'base64'),
    })),
  });
  expect(uploaded.map(({ filename }) => filename)).toEqual(names);
  expect(new Set(uploaded.map(({ document_id }) => document_id)).size).toBe(3);
  const listed = await page.request.get('/upload', {
    headers: { 'X-User-ID': user }, params: { domain: 'education' },
  });
  expect(listed.status()).toBe(200);
  expect((await listed.json()).map(({ id }) => id).sort())
    .toEqual(uploaded.map(({ document_id }) => document_id).sort());
});

test('Swagger demonstrates prompts, follow-up context, history, and sharing', async ({ page }) => {
  const owner = `swagger-owner-${randomUUID()}`;
  const recipient = `swagger-recipient-${randomUUID()}`;
  const prompt = 'Explain the answer in one sentence.';
  await page.goto('/docs');
  await execute(page, 'PUT', '/me/system-prompt', { user: owner, body: { prompt } });
  expect(await execute(page, 'GET', '/me/system-prompt', { user: owner })).toMatchObject({ prompt });
  expect(await execute(page, 'GET', '/me/system-prompt', { user: recipient })).toMatchObject({ prompt: '' });

  const { id } = await execute(page, 'POST', '/conversations', {
    user: owner, status: 201, body: { title: 'Swagger demo', domain: 'education' },
  });
  const first = 'What was the Continental Congress?';
  const followUp = 'What did it do next?';
  await execute(page, 'POST', '/upload', {
    user: owner, domain: 'education', status: 201,
    files: [{ name: 'congress.txt', mimeType: 'text/plain', buffer: Buffer.from(`${first} ${followUp}`) }],
  });
  for (const message of [first, followUp]) {
    const { reply } = await execute(page, 'POST', '/chat', { user: owner, body: { conversation_id: id, message } });
    expect(reply).toContain(first);
    if (message === followUp) expect(reply).toContain('Conversation history (prior messages):');
  }
  const history = await execute(page, 'GET', '/conversations/{conversation_id}/messages', { user: owner, id });
  expect(history.map(({ role, status }) => [role, status])).toEqual([
    ['user', 'completed'], ['assistant', 'completed'], ['user', 'completed'], ['assistant', 'completed'],
  ]);
  expect([history[0].content, history[2].content]).toEqual([first, followUp]);

  const shares = '/conversations/{conversation_id}/shares';
  const shared = '/shared/{conversation_id}';
  await execute(page, 'PUT', shares, { user: owner, id, body: { user_ids: [recipient] } });
  expect(await execute(page, 'GET', shared, { user: recipient, id })).toMatchObject({ messages: history });
  await execute(page, 'PUT', shares, { user: owner, id, body: { user_ids: [] } });
  await execute(page, 'GET', shared, { user: recipient, id, status: 404 });
});

test('Swagger uploads PDF, DOCX, and TXT and retrieves evidence from the correct corpus', async ({ page }) => {
  const user = `swagger-ingestion-${randomUUID()}`;
  const samples = JSON.parse(execFileSync(process.env.RAWBERRY_PYTHON || 'python', ['-B', '-c', `
import base64
import json
from docx_samples import make_docx
from pdf_samples import make_pdf

samples = [make_pdf('Harborcrane registry code is BANYAN-41.'), make_docx('Schoolhouse registry code is LARCH-83.')]
print(json.dumps([base64.b64encode(sample).decode() for sample in samples]))
`], { cwd: fileURLToPath(new URL('../../../rawberry-api/tests/', import.meta.url)), encoding: 'utf8' }));
  await page.goto('/docs');
  const medical = await execute(page, 'POST', '/uploadmedical', {
    status: 201,
    files: [{ name: `medical-${user}.pdf`, mimeType: 'application/pdf', buffer: Buffer.from(samples[0], 'base64') }],
  });
  const education = await execute(page, 'POST', '/uploadedu', {
    status: 201,
    files: [
      { name: `education-${user}.docx`, mimeType: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document', buffer: Buffer.from(samples[1], 'base64') },
      { name: `education-${user}.txt`, mimeType: 'text/plain', buffer: Buffer.from('Archive inventory notes. '.repeat(100)) },
    ],
  });
  expect([...medical, ...education].map(({ embedding_status }) => embedding_status)).toEqual(['completed', 'completed', 'completed']);
  expect(education[1].chunk_count).toBeGreaterThan(1);

  for (const [domain, expected, other] of [['medical', 'BANYAN-41', 'LARCH-83'], ['education', 'LARCH-83', 'BANYAN-41']]) {
    const { id } = await execute(page, 'POST', '/conversations', {
      user, status: 201, body: { title: `Swagger ${domain} retrieval`, domain },
    });
    const { reply } = await execute(page, 'POST', '/chat', {
      user, body: { conversation_id: id, message: 'What is the harborcrane or schoolhouse registry code?' },
    });
    expect(reply).toContain(expected);
    expect(reply).not.toContain(other);
  }
});

test('Swagger shows claim support for exact quotes and assessed paraphrases', async ({ page }) => {
  const user = `swagger-citations-${randomUUID()}`;
  const text = `Registry marker ${user} is PINE-724.`;
  await page.goto('/docs');
  const uploaded = await execute(page, 'POST', '/uploadedu', {
    status: 201,
    files: [{ name: `${user}.txt`, mimeType: 'text/plain', buffer: Buffer.from(text) }],
  });
  const { id } = await execute(page, 'POST', '/conversations', {
    user, status: 201, body: { title: 'Retrieval citations', domain: 'education' },
  });
  const answer = await execute(page, 'POST', '/chat', {
    user, body: { conversation_id: id, message: text },
    scores: ['Retrieval match: 100%', 'Claim support: 100% · 1 of 1 claims supported'],
  });
  expect(answer.retrieval_match_percent).toBe(100);
  expect(answer.reply).toContain('[1].');
  expect(answer.sources).toEqual([{
    citation_id: 1, document_id: uploaded[0].document_id, filename: user + '.txt',
    authors: [], page_number: null, passage: text,
  }]);
  expect(answer.retrieved_sources).toContainEqual({
    document_id: uploaded[0].document_id, filename: `${user}.txt`, page_number: null,
    chunk_index: 0, excerpt: text, source_start_line: 1, source_end_line: 1, citation_id: 1, authors: [],
  });
  const paraphrase = await execute(page, 'POST', '/chat', {
    user, body: { conversation_id: id, message: text.slice(0, -1) },
    scores: ['Retrieval match: 100%', 'Claim support: 100% · 1 of 1 claims supported'],
    claim: { text: 'The code is PINE-724.', quote: text, filename: user + '.txt' },
  });
  expect(paraphrase.answer_support).toMatchObject({ percent: 0, claim_support_percent: 100 });
  expect(paraphrase.answer_support.claims[0]).toMatchObject({
    verified: false, citation: null, reason: 'answer_differs_from_source_quote', support_status: 'supported',
    source_quote: { document_id: uploaded[0].document_id, quote: text },
  });
  const history = await execute(page, 'GET', '/conversations/{conversation_id}/messages', { user, id });
  expect(history[3].answer_support).toEqual(paraphrase.answer_support);
  expect(history[1].sources).toEqual(answer.sources);
  expect(history[1].retrieved_sources).toEqual(answer.retrieved_sources);
  expect(history[1].retrieval_match_percent).toBe(100);
  expect(history[1].answer_support).toEqual(answer.answer_support);
  expect(answer.answer_support).toMatchObject({ percent: 100, verified_claims: 1, total_claims: 1 });

  const unsupported = await execute(page, 'POST', '/chat', {
    user, body: { conversation_id: id, message: text.toUpperCase() },
    scores: ['Retrieval match: 100%', 'Claim support: Unavailable'],
  });
  expect(unsupported.answer_support).toBeNull();
});

test('Swagger credits a paraphrase supported by adjacent sentences in extracted text', async ({ page }) => {
  const user = `swagger-quote-format-${randomUUID()}`;
  const filename = 'clerk-registry.txt';
  const quote = 'The clerk’s office keeps the registry.It lists 25 patients.';
  const message = 'How many patients are in the registry kept by the clerk’s office?';
  await page.goto('/docs');
  await execute(page, 'POST', '/upload', {
    user, domain: 'education', status: 201,
    files: [{ name: filename, mimeType: 'text/plain', buffer: Buffer.from(quote) }],
  });
  const { id } = await execute(page, 'POST', '/conversations', {
    user, status: 201, body: { title: 'Adjacent evidence sentences', domain: 'education' },
  });
  const { answer_support: scores } = await execute(page, 'POST', '/chat', {
    user, body: { conversation_id: id, message },
    support: { label: 'Claim support: 100% · 1 of 1 claims supported', citations: [filename] },
    claim: { text: 'The registry kept by the clerk’s office lists 25 patients.', quote, filename },
  });
  expect(scores).toMatchObject({ percent: 0, claim_support_percent: 100, supported_claims: 1 });
  const history = await execute(page, 'GET', '/conversations/{conversation_id}/messages', { user, id });
  expect(history[1].answer_support).toEqual(scores);
});

test('Swagger scores and saves five claim support cases using the three local PDFs', async ({ page }) => {
  const pdfDir = process.env.RAWBERRY_PDF_DIR;
  test.skip(!pdfDir, 'Set RAWBERRY_PDF_DIR to the directory containing the three demo PDFs');
  test.setTimeout(180_000);
  page.setDefaultTimeout(90_000);

  const cases = JSON.parse(readFileSync(new URL('../fixtures/pdf-claim-support.json', import.meta.url), 'utf8'));
  const names = [...new Set(cases.flatMap(({ claims }) => claims.map(([, filename]) => filename)).filter(Boolean))];
  const user = `swagger-pdf-support-${randomUUID()}`;
  const documentIds = new Map();
  await page.goto('/docs');
  for (const name of names) {
    const [uploaded] = await execute(page, 'POST', '/upload', {
      user, domain: 'education', status: 201, files: [resolve(pdfDir, name)],
    });
    expect(uploaded.filename).toBe(name);
    expect(uploaded.chunk_count).toBeGreaterThan(0);
    documentIds.set(name, uploaded.document_id);
  }
  const listed = await execute(page, 'GET', '/upload', { user, domain: 'education' });
  expect(listed.map(({ id }) => id).sort()).toEqual([...documentIds.values()].sort());

  const { id } = await execute(page, 'POST', '/conversations', {
    user, status: 201, body: { domain: 'education', title: 'Claim support with three PDFs' },
  });
  const responses = [];
  for (const { name, question, expectedPercent, pdfPage, claims } of cases) {
    await test.step(name, async () => {
      const supported = claims.filter(([, , , assessment]) => assessment === 'supported').length;
      const label = expectedPercent === null
        ? 'Claim support: Unavailable'
        : `Claim support: ${expectedPercent}% · ${supported} of ${claims.length} claims supported`;
      const filenames = claims.map(([, filename]) => filename).filter(Boolean);
      const citations = filenames.map(filename => `${filename} · PDF page ${pdfPage}`);
      const response = await execute(page, 'POST', '/chat', {
        user, body: { conversation_id: id, message: question }, support: { label, citations },
      });
      expect(response.reply).not.toContain('<RAWBERRY_EVIDENCE>');
      expect(response.answer_support).toMatchObject({
        percent: 0,
        claim_support_percent: expectedPercent,
        supported_claims: expectedPercent === null ? null : supported,
        total_claims: claims.length,
        claims: claims.map(([text, filename, , assessment]) => ({
          text,
          support_status: assessment,
          source_quote: filename ? { filename, document_id: documentIds.get(filename), page_number: pdfPage } : null,
        })),
      });
      responses.push(response);
    });
  }
  const history = await execute(page, 'GET', '/conversations/{conversation_id}/messages', { user, id });
  const saved = history.filter(({ role }) => role === 'assistant');
  expect(saved.map(({ answer_support }) => answer_support)).toEqual(responses.map(({ answer_support }) => answer_support));
});
