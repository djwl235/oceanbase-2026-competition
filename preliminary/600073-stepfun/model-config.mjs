export const MODEL = Object.freeze({
  id: 'Xenova/all-MiniLM-L6-v2',
  revision: '751bff37182d3f1213fa05d7196b954e230abad9',
  localName: 'minilm-l6-v2',
  dimensions: 384,
  pooling: 'mean',
  normalize: true,
  language: 'English; Chinese retrieval quality is not established',
  license: 'Apache-2.0',
});
export const MODEL_FILES = Object.freeze([
  'config.json', 'tokenizer.json', 'tokenizer_config.json',
  'onnx/model.onnx', 'onnx/model_fp16.onnx', 'onnx/model_quantized.onnx',
]);
export function signature(dtype) {
  if (!['fp32', 'fp16', 'q8'].includes(dtype)) throw new Error('unsupported precision');
  return `${MODEL.id}@${MODEL.revision}:${dtype}:${MODEL.pooling}:${MODEL.dimensions}`;
}
