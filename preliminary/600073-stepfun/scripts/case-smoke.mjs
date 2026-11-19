import assert from 'node:assert/strict';
const base = process.env.COURSE_API || 'http://127.0.0.1:8879';
const collection = `identity_${Date.now()}`;
const names = ['File.md', 'file.md', 'café.md', 'cafe.md'];
const v = Array.from({ length: 384 }, (_, i) => i === 0 ? 1 : 0);
async function call(path, method = 'GET', value) {
  const response = await fetch(base + '/api/' + path, { method, headers: { 'Content-Type': 'application/json' }, body: value ? JSON.stringify(value) : undefined });
  return { status: response.status, ...await response.json() };
}
try {
  assert.equal((await call('collections', 'POST', { name: collection, dtype: 'q8' })).status, 200);
  let response = await call('ingest', 'POST', { collection, dtype: 'q8', records: names.map((name, i) => ({
    docId: name, title: name, index: 0, content: `distinct identity document ${i} atomic source`, vector: v })) });
  console.log(JSON.stringify({ stage: 'ingest-distinct-source-identities', response }));
  assert.equal(response.status, 200);
  assert.equal(response.files.length, 4);
  response = await call('ingest', 'POST', { collection, dtype: 'q8', records: [{ docId: names[0], title: names[0], index: 0, content: 'updated uppercase source only', vector: v }] });
  assert.equal(response.status, 200); assert.equal(response.files.length, 4);
  await call('document', 'DELETE', { collection, docId: names[0] });
  const state = await call(`stats?collection=${collection}`);
  assert.deepEqual(state.files.map(r => r.doc_id).sort(), names.slice(1).sort());
  console.log(JSON.stringify({ status: 'PASSED', fixtureVectors: true, checks: [
    'case and accent distinct source identities', 'replace one identity preserves others', 'delete one identity preserves others' ] }, null, 2));
} finally {
  for (const docId of names) await call('document', 'DELETE', { collection, docId });
}
