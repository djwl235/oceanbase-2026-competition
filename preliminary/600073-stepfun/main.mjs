import './style.css';
import { MODEL } from './model-config.mjs';
import { splitDocument, retrievalMetrics } from './browser-domain.mjs';
import { SAMPLE_DOCS, SAMPLE_QUERIES } from './sample-courses.mjs';

const $ = id => document.getElementById(id);
const worker = new Worker(new URL('./embedding.worker.mjs', import.meta.url), { type: 'module' });
const pending = new Map();
let sequence = 0, backend = null, activeCollection = null, busy = false, requestEpoch = 0;
const session = { startedAt: new Date().toISOString(), userAgent: navigator.userAgent, model: MODEL, events: [], evaluations: [] };
worker.onmessage = ({ data }) => {
  if (data.progress) { if (busy) $('status').textContent = `正在读取本机模型文件 ${data.file || ''} ${Math.round(data.percent)}%`; return; }
  const item = pending.get(data.id);
  if (!item) return;
  pending.delete(data.id);
  data.ok ? item.resolve(data.result) : item.reject(new Error(data.error));
};
worker.onerror = error => { for (const item of pending.values()) item.reject(new Error(error.message)); pending.clear(); };
function call(type, payload = {}) {
  const id = ++sequence;
  return new Promise((resolve, reject) => { pending.set(id, { resolve, reject }); worker.postMessage({ id, type, payload }); });
}
async function api(path, options = {}) {
  const response = await fetch(`/api/${path}`, { ...options, headers: { 'Content-Type': 'application/json' } });
  const value = await response.json();
  if (!response.ok) throw new Error(value.error || `HTTP ${response.status}`);
  return value;
}
const post = (path, value) => api(path, { method: 'POST', body: JSON.stringify(value) });
function log(type, value) { session.events.push({ time: new Date().toISOString(), type, ...value }); }
async function operation(fn) {
  if (busy) return;
  busy = true;
  for (const id of ['load', 'switch', 'sample', 'search', 'files', 'evaluate', 'collection']) $(id).disabled = true;
  try { await fn(); } catch (error) { $('status').textContent = error.message; log('error', { error: error.message }); }
  finally { busy = false; for (const id of ['load', 'switch', 'sample', 'search', 'files', 'evaluate', 'collection']) $(id).disabled = false; }
}
function showBackend() {
  $('backend').textContent = `${backend.device === 'webgpu' ? 'WebGPU' : 'WASM'} · ${backend.dtype.toUpperCase()} · 本地推理`;
  $('model-note').textContent = `${MODEL.id} · 固定版本 ${MODEL.revision.slice(0, 8)} · 384 维；加载 ${Math.round(backend.loadMs)}ms / 预热 ${Math.round(backend.warmMs)}ms。${backend.fallbackReason || 'WebGPU/FP16 已启用。'} 英文资料已设置验证样例，中文质量未评估。`;
}
async function selectCollection() {
  if (!backend) throw new Error('请先加载本地模型');
  const base = $('collection').value.trim().toLowerCase();
  $('collection').value = base;
  activeCollection = `${base}-${backend.dtype}`;
  await post('collections', { name: activeCollection, dtype: backend.dtype });
  requestEpoch++;
  $('results').replaceChildren();
  await refresh();
}
async function refresh() {
  if (!activeCollection) return;
  const current = activeCollection;
  const state = await api(`stats?collection=${encodeURIComponent(current)}`);
  if (current !== activeCollection) return;
  $('counts').textContent = `${state.files.length} 份资料 · ${state.chunks} 个段落 · ${current}`;
}
async function load() {
  const started = performance.now();
  backend = await call('load', { device: new URLSearchParams(location.search).get('device') || 'auto' });
  showBackend();
  log('model-ready', { ...backend, totalWaitMs: performance.now() - started });
  await selectCollection();
  $('status').textContent = `本地模型已就绪。${backend.fallbackReason || ''} 可导入课程资料。`;
}
async function importDocuments(documents) {
  if (!backend) throw new Error('请先加载本地模型');
  const started = performance.now(), collection = activeCollection, epoch = requestEpoch;
  const records = documents.flatMap(doc => splitDocument(doc.content).map((content, index) => ({ docId: doc.docId, title: doc.title, index, content })));
  if (records.length > 128) throw new Error('每次最多128个段落，请分次导入');
  $('status').textContent = `正在浏览器本地处理 ${records.length} 个段落…`;
  // Same-device alternating measurements favor 4 on WebGPU and 1 on WASM.
  const batchSize = backend.device === 'webgpu' ? 4 : 1;
  const vectors = await call('embed', { texts: records.map(r => `${r.title}\n${r.content}`), batchSize });
  const requestStarted = performance.now();
  const result = await post('ingest', { collection, dtype: backend.dtype, records: records.map((r, i) => ({ ...r, vector: vectors.vectors[i] })) });
  const metrics = { collection, count: records.length, embeddingMs: vectors.embeddingMs,
    writeMs: result.writeMs, visibilityMs: result.visibilityMs, requestMs: performance.now() - requestStarted,
    endToEndMs: performance.now() - started, backend: backend.device, dtype: backend.dtype, batchSize };
  log('ingest', metrics);
  if (epoch !== requestEpoch || collection !== activeCollection) return;
  await refresh();
  $('status').textContent = `已保存 ${records.length} 个段落；本地向量化 ${Math.round(vectors.embeddingMs)}ms，写入 ${Math.round(result.writeMs)}ms，可见性读取 ${Math.round(result.visibilityMs)}ms。`;
}
function showHits(hits) {
  $('results').replaceChildren();
  if (!hits.length) { const empty = document.createElement('p'); empty.className = 'empty'; empty.textContent = '这个资料集还没有可检索的内容。'; $('results').append(empty); }
  for (const hit of hits) {
    const article = document.createElement('article'); article.className = 'hit';
    const meta = document.createElement('div'); meta.className = 'meta';
    meta.textContent = `${hit.doc_id} · 段落 ${Number(hit.chunk_index) + 1} · RRF ${Number(hit.score).toFixed(5)} · 距离 ${Number(hit.distance).toFixed(3)} · 全文相关度 ${Number(hit.keyword_score).toFixed(3)}`;
    const heading = document.createElement('h3'); heading.textContent = hit.title;
    const content = document.createElement('p'); content.textContent = hit.content;
    article.append(meta, heading, content); $('results').append(article);
  }
}
async function search() {
  if (!backend) throw new Error('请先加载本地模型');
  const query = $('query').value.trim();
  if (!query) throw new Error('请输入问题');
  const epoch = ++requestEpoch, collection = activeCollection, started = performance.now();
  const local = await call('embed', { texts: [query], batchSize: 1 });
  const response = await post('search', { collection, dtype: backend.dtype, query, vector: local.vectors[0], topk: 6 });
  if (epoch !== requestEpoch || collection !== activeCollection) return;
  const total = performance.now() - started;
  showHits(response.hits);
  $('timing').textContent = `向量化 ${Math.round(local.embeddingMs)}ms / seekdb ${Math.round(response.databaseMs)}ms / 总计 ${Math.round(total)}ms`;
  $('status').textContent = `返回 ${response.hits.length} 条证据；向量候选、全文候选和 RRF 融合由 seekdb 一条候选 SQL 完成。`;
  log('query', { query, collection, queryEmbeddingMs: local.embeddingMs, databaseMs: response.databaseMs,
    endToEndMs: total, candidateSqlStatements: response.candidateSqlStatements, hits: response.hits });
}
async function evaluate() {
  if (!backend) throw new Error('请先加载本地模型');
  const originalDevice = backend.device, run = { startedAt: new Date().toISOString(), userAgent: navigator.userAgent,
    inferenceLocation: 'browser-worker', model: MODEL, dataset: 'six-original-course-cards-v1', queries: SAMPLE_QUERIES,
    manifest: await api('model-manifest'), variants: [] };
  const prefix = `eval_${Date.now()}`;
  try {
    for (const dtype of ['fp32', 'q8', ...(originalDevice === 'webgpu' ? ['fp16'] : [])]) {
      $('status').textContent = `正在浏览器中运行 ${dtype.toUpperCase()} 对照；请保持页面打开。`;
      const state = await call('load', { device: dtype === 'fp16' ? 'auto' : 'wasm', dtype });
      if (state.dtype !== dtype) { run.variants.push({ requested: dtype, status: 'UNSUPPORTED', actual: state }); continue; }
      const collection = `${prefix}_${dtype}`;
      await post('collections', { name: collection, dtype });
      const rawBatchRuns = [];
      for (const batchSize of [1, 4, 4, 1, 1, 4]) {
        const local = await call('embed', { texts: SAMPLE_DOCS.map(d => `${d.title}\n${d.content}`), batchSize });
        rawBatchRuns.push({ batchSize, elapsedMs: local.embeddingMs, texts: SAMPLE_DOCS.length });
      }
      const docs = await call('embed', { texts: SAMPLE_DOCS.map(d => `${d.title}\n${d.content}`), batchSize: 4 });
      const write = await post('ingest', { collection, dtype, records: SAMPLE_DOCS.map((d, i) => ({ ...d, index: 0, vector: docs.vectors[i] })) });
      const queryVectors = await call('embed', { texts: SAMPLE_QUERIES.map(q => q.query), batchSize: 4 });
      const results = [];
      for (let i = 0; i < SAMPLE_QUERIES.length; i++) {
        const response = await post('search', { collection, dtype, query: SAMPLE_QUERIES[i].query, vector: queryVectors.vectors[i], topk: 3 });
        results.push({ ...SAMPLE_QUERIES[i], ...retrievalMetrics(response.hits, SAMPLE_QUERIES[i].relevant),
          databaseMs: response.databaseMs, hits: response.hits });
      }
      run.variants.push({ dtype, status: 'PASSED_EXECUTION', backend: state, rawBatchRuns,
        documentEmbeddingMs: docs.embeddingMs, queryEmbeddingMs: queryVectors.embeddingMs,
        writeMs: write.writeMs, visibilityMs: write.visibilityMs, results,
        recallAt3: results.reduce((n, r) => n + r.recallAt3, 0) / results.length,
        ndcgAt3: results.reduce((n, r) => n + r.ndcgAt3, 0) / results.length });
      $('metrics').textContent = JSON.stringify(run, null, 2);
    }
    run.finishedAt = new Date().toISOString();
    session.evaluations.push(run);
    const saved = await post('benchmarks', run);
    $('metrics').textContent = JSON.stringify({ ...run, saved: saved.file }, null, 2);
    $('status').textContent = '量化与批处理对照已完成，原始记录已保存；不代表正式比赛得分。';
  } finally {
    backend = await call('load', { device: originalDevice === 'wasm' ? 'wasm' : 'auto' });
    showBackend();
    if (run.finishedAt) $('status').textContent = `对照已完成并保存原始记录；已恢复 ${backend.device === 'webgpu' ? 'WebGPU' : 'WASM'}/${backend.dtype}，可以继续检索。`;
  }
}
$('load').onclick = () => operation(load);
$('switch').onclick = () => operation(async () => { await selectCollection(); $('status').textContent = `已切换到 ${activeCollection}，状态来自 seekdb。`; });
$('sample').onclick = () => operation(() => importDocuments(SAMPLE_DOCS));
$('search').onclick = () => operation(search);
$('query').onkeydown = event => { if (event.key === 'Enter') $('search').click(); };
$('evaluate').onclick = () => operation(evaluate);
$('files').onchange = () => operation(async () => {
  const files = [...$('files').files];
  if (!files.length) return;
  if (files.length > 10 || files.some(file => file.size > 200000 || !/\.(md|txt)$/i.test(file.name))) throw new Error('每次最多10个文本文件，每个最多200KB');
  const docs = await Promise.all(files.map(async file => ({ docId: file.name, title: file.name, content: await file.text() })));
  await importDocuments(docs); $('files').value = '';
});
$('export').onclick = () => {
  const blob = new Blob([JSON.stringify(session, null, 2)], { type: 'application/json' });
  const url = URL.createObjectURL(blob), a = document.createElement('a');
  a.href = url; a.download = `course-vectors-${Date.now()}.json`; a.click(); setTimeout(() => URL.revokeObjectURL(url), 1000);
};
api('health').then(value => { $('database').textContent = `seekdb 已连接 · ${value.hybrid}`; log('database-ready', value); })
  .catch(error => { $('database').textContent = 'seekdb 尚未连接'; $('status').textContent = error.message; });
