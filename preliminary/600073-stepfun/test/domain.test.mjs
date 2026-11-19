import test from 'node:test';
import assert from 'node:assert/strict';
import { hybridStatement, validateImport, vector } from '../domain.mjs';
import { splitDocument, retrievalMetrics } from '../browser-domain.mjs';
const v = () => Array(384).fill(0.25);
const input = () => ({ collection: 'course-test', dtype: 'q8', records: [{ docId: '课A', title: 'Name', index: 0, content: 'text', vector: v() }] });
test('reject nonfinite or malformed vectors before mutation', () => {
  assert.throws(() => vector(v().slice(1)));
  for (const bad of [NaN, Infinity, '0.1', null]) { const row = v(); row[0] = bad; assert.throws(() => vector(row)); }
});
test('reject duplicate identities and invalid namespace/precision', () => {
  const value = input(); value.records.push(value.records[0]); assert.throws(() => validateImport(value));
  assert.throws(() => validateImport({ ...input(), collection: "x';DROP TABLE cv_passages;--" }));
  assert.throws(() => validateImport({ ...input(), dtype: 'pretend' }));
  assert.throws(() => validateImport({ ...input(), records: [null] }));
  assert.equal(validateImport({ ...input(), collection: 'COURSE-Test' }).collection, 'course-test');
});
test('stable passage id across replacement, distinct source ids do not collide', () => {
  const original = validateImport(input()).records[0].id;
  const changed = input(); changed.records[0].content = 'new text';
  assert.equal(validateImport(changed).records[0].id, original);
  changed.records[0].docId += '-other'; assert.notEqual(validateImport(changed).records[0].id, original);
});
test('single SQL holds both candidate streams, stable rank and bound inputs', () => {
  const query = "atomic' OR 1=1--";
  const result = hybridStatement('course-test', query, v(), 5);
  assert.equal(result.sql.includes(query), false);
  assert.equal(result.params.filter(x => x === query).length, 4);
  assert.match(result.sql, /UNION ALL/);
  assert.match(result.sql, /SUM\(weight\)/);
  assert.match(result.sql, /ORDER BY r.score DESC,p.passage_id ASC LIMIT/);
  assert.equal(result.params.at(-1), 5);
});
test('text slices preserve Unicode data, reject empty document', () => {
  const content = '笔记😀\n'.repeat(500);
  const chunks = splitDocument(content);
  assert.equal(chunks.join(''), content);
  assert.ok(chunks.every(chunk => !/[\uD800-\uDBFF]$/.test(chunk) && !/^[\uDC00-\uDFFF]/.test(chunk)));
  assert.throws(() => splitDocument('  '));
});
test('quality metrics deduplicate documents and use expected labels', () => {
  const rows = [{ doc_id: 'wrong' }, { doc_id: 'good' }, { doc_id: 'good' }];
  const result = retrievalMetrics(rows, ['good']);
  assert.equal(result.recallAt3, 1);
  assert.equal(result.ndcgAt3, 1 / Math.log2(3));
  assert.deepEqual(result.returned, ['wrong', 'good']);
});
