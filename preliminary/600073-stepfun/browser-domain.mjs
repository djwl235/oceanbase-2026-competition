export function splitDocument(text, size = 900) {
  if (typeof text !== 'string' || !text.trim() || text.length > 100000) throw new Error('文档须为 1–100000 字符的文本');
  const chunks = [], characters = Array.from(text);
  for (let start = 0; start < characters.length; start += size) chunks.push(characters.slice(start, start + size).join(''));
  return chunks;
}
export function retrievalMetrics(hits, relevant, k = 3) {
  const docs = [...new Set(hits.map(h => h.doc_id))].slice(0, k);
  const labels = new Set(relevant);
  const found = docs.filter(id => labels.has(id)).length;
  const dcg = docs.reduce((s, id, i) => s + (labels.has(id) ? 1 / Math.log2(i + 2) : 0), 0);
  const ideal = Array.from({ length: Math.min(k, labels.size) }, (_, i) => 1 / Math.log2(i + 2)).reduce((a, b) => a + b, 0);
  return { recallAt3: found / labels.size, ndcgAt3: ideal ? dcg / ideal : 0, returned: docs };
}
