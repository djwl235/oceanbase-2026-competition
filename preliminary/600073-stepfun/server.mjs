import { createServer } from 'node:http';
import { mkdir, stat, writeFile } from 'node:fs/promises';
import { randomUUID } from 'node:crypto';
import { createReadStream } from 'node:fs';
import { resolve, dirname, extname, sep } from 'node:path';
import { fileURLToPath } from 'node:url';
import { SeekdbClient } from 'seekdb';
import mysql from 'mysql2/promise';
import { MODEL, MODEL_FILES, signature } from './model-config.mjs';
import { collectionName, hybridStatement, text, validateImport } from './domain.mjs';

const ROOT = dirname(fileURLToPath(import.meta.url));
const MODEL_ROOT = resolve(process.env.MODEL_DIRECTORY || resolve(ROOT, 'models'));
const config = { host: process.env.SEEKDB_HOST || '127.0.0.1', port: Number(process.env.SEEKDB_PORT || 2881),
  user: process.env.SEEKDB_USER || 'root', password: process.env.SEEKDB_PASSWORD || '',
  database: process.env.SEEKDB_DATABASE || 'test' };
const client = new SeekdbClient(config);
const pool = mysql.createPool({ ...config, charset: 'utf8mb4', connectionLimit: 3,
  waitForConnections: true, multipleStatements: false, connectTimeout: 10000 });
const execute = (sql, params = []) => client.execute(sql, params);
const queues = new Map();
const serialized = async (key, fn) => {
  const previous = queues.get(key) || Promise.resolve();
  const task = previous.catch(() => {}).then(fn);
  queues.set(key, task);
  try { return await task; } finally { if (queues.get(key) === task) queues.delete(key); }
};
async function initialize() {
  await execute(`CREATE TABLE IF NOT EXISTS cv_collections (
    name VARCHAR(64) PRIMARY KEY,profile VARCHAR(255) NOT NULL) DEFAULT CHARSET=utf8mb4`);
  await execute(`CREATE TABLE IF NOT EXISTS cv_passages (
    collection_id VARCHAR(64) NOT NULL,passage_id CHAR(64) NOT NULL,doc_id VARCHAR(128) NOT NULL,
    title VARCHAR(256) NOT NULL,chunk_index INT NOT NULL,content TEXT NOT NULL,
    embedding VECTOR(384) NOT NULL,PRIMARY KEY(collection_id,passage_id),KEY cv_source(collection_id,doc_id),
    FULLTEXT KEY cv_text(content) WITH PARSER space) ORGANIZATION=HEAP`);
}
async function profileFor(name, profile) {
  const rows = await execute('SELECT profile FROM cv_collections WHERE name=?', [name]);
  if (!rows.length) throw new Error('create the collection first');
  if (rows[0].profile !== profile) throw new Error('collection model/precision differs; select a matching collection');
}
async function metadata(collection) {
  const rows = await execute('SELECT doc_id COLLATE utf8mb4_bin AS doc_id,MAX(title) AS title,COUNT(*) AS chunks FROM cv_passages WHERE collection_id=? GROUP BY doc_id COLLATE utf8mb4_bin ORDER BY doc_id', [collection]);
  return { collection, files: rows, chunks: rows.reduce((n, r) => n + Number(r.chunks), 0) };
}
async function ingest(input) {
  const value = validateImport(input);
  return serialized(value.collection, async () => {
    await profileFor(value.collection, value.profile);
    const connection = await pool.getConnection();
    const started = performance.now();
    try {
      await connection.beginTransaction();
      // Lock the collection metadata so independent processes obey the same order.
      const [current] = await connection.execute('SELECT profile FROM cv_collections WHERE name=? FOR UPDATE', [value.collection]);
      if (current[0]?.profile !== value.profile) throw new Error('collection profile changed');
      const docIds = [...new Set(value.records.map(r => r.docId))];
      const placeholders = docIds.map(() => '?').join(',');
      await connection.execute(`DELETE FROM cv_passages WHERE collection_id=? AND doc_id COLLATE utf8mb4_bin IN (${placeholders})`, [value.collection, ...docIds]);
      const values = value.records.map(r => [value.collection, r.id, r.docId, r.title, r.index, r.content, r.embedding]);
      await connection.query('INSERT INTO cv_passages(collection_id,passage_id,doc_id,title,chunk_index,content,embedding) VALUES ?', [values]);
      await connection.commit();
      const writeMs = performance.now() - started;
      const visibilityStarted = performance.now();
      const state = await metadata(value.collection); // Actual DB read after commit, including SDK data path.
      const expected = new Map(docIds.map(id => [id, value.records.filter(r => r.docId === id).length]));
      const visible = new Map(state.files.map(row => [row.doc_id, Number(row.chunks)]));
      for (const [id, count] of expected) if (visible.get(id) !== count) throw new Error('committed visibility count mismatch');
      return { ...state, imported: values.length, writeMs, visibilityMs: performance.now() - visibilityStarted,
        indexRefresh: 'transaction-commit-and-visible-read', storage: 'seekdb', sdk: 'seekdb-js' };
    } catch (error) { await connection.rollback(); throw error; } finally { connection.release(); }
  });
}
function json(res, status, value) {
  const body = JSON.stringify(value);
  res.writeHead(status, { 'Content-Type': 'application/json; charset=utf-8', 'Content-Length': Buffer.byteLength(body), 'Cache-Control': 'no-store' });
  res.end(body);
}
async function body(req) {
  let size = 0, chunks = [];
  for await (const chunk of req) {
    size += chunk.length;
    if (size > 4 * 1024 * 1024) throw new Error('request exceeds 4 MiB');
    chunks.push(chunk);
  }
  try { return JSON.parse(Buffer.concat(chunks).toString('utf8')); }
  catch { throw new Error('invalid JSON request'); }
}
const contentTypes = { '.js': 'text/javascript', '.mjs': 'text/javascript', '.wasm': 'application/wasm', '.json': 'application/json', '.onnx': 'application/octet-stream', '.html': 'text/html', '.css': 'text/css' };
async function serveFile(res, target) {
  const info = await stat(target);
  res.writeHead(200, { 'Content-Type': contentTypes[extname(target)] || 'application/octet-stream',
    'Content-Length': info.size, 'Cache-Control': target.includes(`${sep}models${sep}`) ? 'public,max-age=31536000,immutable' : 'no-cache' });
  createReadStream(target).pipe(res);
}
async function route(req, res) {
  const url = new URL(req.url, 'http://localhost');
  if (req.method === 'GET' && url.pathname === '/api/health') {
    const rows = await execute('SELECT VERSION() AS version');
    return json(res, 200, { ok: true, version: rows[0].version, storage: 'seekdb', sdk: 'seekdb-js',
      hybrid: 'single-sql-rrf', vector: 'exact-l2', fulltext: 'space', model: MODEL });
  }
  if (req.method === 'GET' && url.pathname === '/api/model-manifest') {
    return serveFile(res, resolve(MODEL_ROOT, 'manifest.json'));
  }
  if (req.method === 'GET' && url.pathname.startsWith('/models/')) {
    const file = decodeURIComponent(url.pathname.slice(`/models/${MODEL.localName}/`.length));
    if (!url.pathname.startsWith(`/models/${MODEL.localName}/`) || !MODEL_FILES.includes(file)) return json(res, 404, { error: 'unknown model asset' });
    return serveFile(res, resolve(MODEL_ROOT, MODEL.localName, file));
  }
  if (req.method === 'GET' && url.pathname.startsWith('/ort/')) {
    const name = url.pathname.slice(5);
    if (!/^ort[-a-z0-9.]+\.(wasm|mjs|js)$/.test(name)) return json(res, 404, { error: 'unknown runtime asset' });
    return serveFile(res, resolve(ROOT, 'node_modules/onnxruntime-web/dist', name));
  }
  if (req.method === 'GET' && url.pathname === '/api/collections') {
    return json(res, 200, { collections: await execute('SELECT name,profile FROM cv_collections ORDER BY name') });
  }
  if (req.method === 'POST' && url.pathname === '/api/collections') {
    const input = await body(req), name = collectionName(input.name), profile = signature(input.dtype);
    await execute('INSERT INTO cv_collections(name,profile) VALUES(?,?) ON DUPLICATE KEY UPDATE name=VALUES(name)', [name, profile]);
    await profileFor(name, profile);
    return json(res, 200, await metadata(name));
  }
  if (req.method === 'GET' && url.pathname === '/api/stats') return json(res, 200, await metadata(collectionName(url.searchParams.get('collection'))));
  if (req.method === 'POST' && url.pathname === '/api/ingest') return json(res, 200, await ingest(await body(req)));
  if (req.method === 'POST' && url.pathname === '/api/search') {
    const input = await body(req);
    await profileFor(collectionName(input.collection), signature(input.dtype));
    const query = hybridStatement(input.collection, input.query, input.vector, input.topk ?? 6), started = performance.now();
    const hits = await execute(query.sql, query.params);
    return json(res, 200, { hits, databaseMs: performance.now() - started, hybrid: 'single-sql-rrf', candidateSqlStatements: 1, profileSqlStatements: 1 });
  }
  if (req.method === 'POST' && url.pathname === '/api/benchmarks') {
    const value = await body(req);
    if (value.inferenceLocation !== 'browser-worker' || !Array.isArray(value.variants) || !value.variants.length) throw new Error('invalid browser benchmark');
    const file = `browser-${new Date().toISOString().replaceAll(':', '-')}-${randomUUID()}.json`;
    await mkdir(resolve(ROOT, 'results'), { recursive: true });
    await writeFile(resolve(ROOT, 'results', file), JSON.stringify(value, null, 2));
    return json(res, 200, { file: `results/${file}` });
  }
  if (req.method === 'DELETE' && url.pathname === '/api/document') {
    const input = await body(req), name = collectionName(input.collection), docId = text(input.docId, 'document', 128);
    await serialized(name, () => execute('DELETE FROM cv_passages WHERE collection_id=? AND doc_id COLLATE utf8mb4_bin=?', [name, docId]));
    return json(res, 200, await metadata(name));
  }
  if (req.method === 'GET' && url.pathname === '/') return serveFile(res, resolve(ROOT, 'dist/index.html'));
  if (req.method === 'GET' && url.pathname.startsWith('/assets/')) {
    const target = resolve(ROOT, 'dist', '.' + url.pathname), prefix = resolve(ROOT, 'dist/assets') + sep;
    if (!target.startsWith(prefix)) return json(res, 400, { error: 'invalid asset path' });
    return serveFile(res, target);
  }
  return json(res, 404, { error: 'not found' });
}
await initialize();
const server = createServer((req, res) => {
  req.setTimeout(15000);
  route(req, res).catch(error => {
    console.error('[request failed]', error.code || error.name, String(error.message).slice(0, 180));
    json(res, /invalid|expected|collection|request exceeds|unsupported|duplicate/.test(error.message) ? 400 : 503,
      { error: /invalid|expected|collection|request exceeds|unsupported|duplicate/.test(error.message) ? error.message : 'seekdb or local asset operation failed' });
  });
});
server.listen(Number(process.env.PORT || 8879), '127.0.0.1', () => console.log(`Course Vectors API http://127.0.0.1:${server.address().port}`));
for (const signal of ['SIGTERM', 'SIGINT']) process.once(signal, () => {
  server.close(async () => { await pool.end(); await client.close(); process.exit(0); });
});
