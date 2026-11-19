import { mkdir, readFile, rename, writeFile } from 'node:fs/promises';
import { createHash } from 'node:crypto';
import { resolve, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';
import { MODEL, MODEL_FILES } from '../model-config.mjs';
const root = resolve(dirname(fileURLToPath(import.meta.url)), '..', 'models');
const manifest = { model: MODEL, files: [], downloadedAt: new Date().toISOString() };
for (const file of MODEL_FILES) {
  const target = resolve(root, MODEL.localName, file);
  await mkdir(dirname(target), { recursive: true });
  const url = `https://huggingface.co/${MODEL.id}/resolve/${MODEL.revision}/${file}`;
  let body;
  try { body = await readFile(target); } catch {
    const response = await fetch(url);
    if (!response.ok) throw new Error(`model file HTTP ${response.status}: ${file}`);
    body = Buffer.from(await response.arrayBuffer());
    if (!body.length) throw new Error(`empty model file: ${file}`);
    await writeFile(target + '.part', body);
    await rename(target + '.part', target);
  }
  manifest.files.push({ file, url, bytes: body.length, sha256: createHash('sha256').update(body).digest('hex') });
  console.log(`${file}: ${body.length} bytes`);
}
const common = manifest.files.filter(f => !f.file.startsWith('onnx/')).reduce((n, f) => n + f.bytes, 0);
const size = name => common + manifest.files.find(f => f.file === name).bytes;
manifest.totalModelBytes = { fp32: size('onnx/model.onnx'), fp16: size('onnx/model_fp16.onnx'), q8: size('onnx/model_quantized.onnx') };
manifest.compressionRatio = { fp16: manifest.totalModelBytes.fp32 / manifest.totalModelBytes.fp16, q8: manifest.totalModelBytes.fp32 / manifest.totalModelBytes.q8 };
await writeFile(resolve(root, 'manifest.json'), JSON.stringify(manifest, null, 2));
await writeFile(resolve(root, '..', 'model-manifest.json'), JSON.stringify(manifest, null, 2));
console.log(JSON.stringify({ totalModelBytes: manifest.totalModelBytes, compressionRatio: manifest.compressionRatio }, null, 2));
