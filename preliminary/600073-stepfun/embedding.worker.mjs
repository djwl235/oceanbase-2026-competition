import { env, pipeline } from '@huggingface/transformers';
import { MODEL, signature } from './model-config.mjs';
env.allowRemoteModels = false;
env.allowLocalModels = true;
env.localModelPath = '/models/';
env.useBrowserCache = true;
env.backends.onnx.wasm.wasmPaths = '/ort/';
env.backends.onnx.wasm.numThreads = 1;
let extractor = null, current = null;
let queue = Promise.resolve();
function progress(event) {
  if (event.status === 'progress' || event.status === 'done') self.postMessage({ progress: true, file: event.file, percent: event.status === 'done' ? 100 : event.progress || 0 });
}
async function create(device, dtype, reason = '') {
  if (extractor) await extractor.dispose();
  extractor = null;
  const started = performance.now();
  const value = await pipeline('feature-extraction', MODEL.localName,
    { device, dtype, local_files_only: true, progress_callback: progress });
  const loadMs = performance.now() - started, warmStart = performance.now();
  try { await value(['warm up course evidence retrieval'], { pooling: MODEL.pooling, normalize: true }); }
  catch (error) { await value.dispose(); throw error; }
  extractor = value;
  current = { device, dtype, fallbackReason: reason, loadMs, warmMs: performance.now() - warmStart,
    signature: signature(dtype), model: MODEL, inferenceLocation: 'browser-worker' };
  return current;
}
async function load(options = {}) {
  if (options.dtype === 'fp32') return create('wasm', 'fp32', '量化质量对照的完整精度基线');
  let reason = '';
  if (options.device !== 'wasm' && navigator.gpu) {
    try {
      const adapter = await navigator.gpu.requestAdapter();
      if (!adapter) throw new Error('浏览器未提供可用 GPU adapter');
      if (!adapter.features.has('shader-f16')) throw new Error('GPU adapter 不支持 shader-f16');
      return await create('webgpu', 'fp16');
    } catch (error) { reason = `WebGPU/FP16 初始化失败：${error.message}`; }
  } else reason = options.device === 'wasm' ? '按测试参数使用 WASM' : '此浏览器未提供 WebGPU';
  return create('wasm', 'q8', reason);
}
async function embed(texts, batchSize = 4) {
  if (!extractor) throw new Error('请先加载模型');
  if (!Array.isArray(texts) || texts.length > 128 || !texts.every(t => typeof t === 'string' && t.trim() && t.length <= 5000)) throw new Error('invalid local embedding input');
  if (![1, 4, 8].includes(batchSize)) throw new Error('invalid batch size');
  const started = performance.now(), vectors = [];
  for (let offset = 0; offset < texts.length; offset += batchSize) {
    const tensor = await extractor(texts.slice(offset, offset + batchSize), { pooling: MODEL.pooling, normalize: true, truncation: true });
    if (tensor.dims[1] !== MODEL.dimensions) throw new Error('model dimension mismatch');
    const rows = tensor.tolist();
    if (!rows.every(v => v.length === MODEL.dimensions && v.every(Number.isFinite))) throw new Error('non-finite model result');
    vectors.push(...rows);
  }
  return { vectors, embeddingMs: performance.now() - started, count: texts.length, batchSize, backend: current };
}
async function handle(message) {
  if (message.type === 'load') return load(message.payload);
  if (message.type === 'embed') return embed(message.payload.texts, message.payload.batchSize || 4);
  if (message.type === 'dispose') { if (extractor) await extractor.dispose(); extractor = null; current = null; return { disposed: true }; }
  throw new Error('unknown worker operation');
}
self.onmessage = event => {
  queue = queue.catch(() => {}).then(async () => {
    try { self.postMessage({ id: event.data.id, ok: true, result: await handle(event.data) }); }
    catch (error) { self.postMessage({ id: event.data.id, ok: false, error: String(error.message || error) }); }
  });
};
