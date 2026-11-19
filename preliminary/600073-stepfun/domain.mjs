import { createHash } from 'node:crypto';
import { MODEL, signature } from './model-config.mjs';
export function text(value, name, max = 200000) {
  if (typeof value !== 'string' || !value.trim() || value.length > max || value.includes('\0')) throw new Error(`invalid ${name}`);
  return value;
}
export function collectionName(value) {
  if (typeof value !== 'string' || !/^[a-zA-Z0-9_-]{1,64}$/.test(value)) throw new Error('collection must contain 1..64 letters, numbers, _ or -');
  return value.toLowerCase();
}
export function vector(value) {
  if (!Array.isArray(value) || value.length !== MODEL.dimensions || !value.every(x => typeof x === 'number' && Number.isFinite(x))) throw new Error('expected 384 finite numeric values');
  return JSON.stringify(value);
}
export function validateImport(input) {
  const collection = collectionName(input?.collection);
  const profile = signature(input?.dtype);
  if (!Array.isArray(input?.records) || !input.records.length || input.records.length > 128) throw new Error('expected 1..128 passages');
  const seen = new Set();
  const records = input.records.map(r => {
    if (!r || typeof r !== 'object' || Array.isArray(r)) throw new Error('invalid passage');
    const docId = text(r.docId, 'document id', 128), title = text(r.title, 'title', 256);
    const content = text(r.content, 'content', 4000);
    if (!Number.isInteger(r.index) || r.index < 0 || r.index > 10000) throw new Error('invalid passage index');
    const id = createHash('sha256').update(`${docId}\0${r.index}`).digest('hex');
    if (seen.has(id)) throw new Error('duplicate document/passage index');
    seen.add(id);
    return { id, docId, title, index: r.index, content, embedding: vector(r.vector) };
  });
  return { collection, profile, records };
}
export function hybridStatement(collection, query, embedding, topk = 6) {
  collection = collectionName(collection); text(query, 'query', 512); vector(embedding);
  if (!Number.isInteger(topk) || topk < 1 || topk > 25) throw new Error('invalid result limit');
  const literal = JSON.stringify(embedding);
  return {
    // seekdb-js 1.4.0 returns rows for statements beginning with SELECT.
    // Keep the complete CTE query inside one SELECT; do not split candidates.
    sql: `SELECT * FROM (WITH dense_candidates AS (
      SELECT passage_id, ROW_NUMBER() OVER(ORDER BY l2_distance(embedding, ?) ASC,passage_id ASC) AS position
      FROM cv_passages WHERE collection_id=? ORDER BY l2_distance(embedding, ?) ASC,passage_id ASC LIMIT 64
    ), keyword_candidates AS (
      SELECT passage_id, ROW_NUMBER() OVER(ORDER BY MATCH(content) AGAINST(? IN NATURAL LANGUAGE MODE) DESC,passage_id ASC) AS position
      FROM cv_passages WHERE collection_id=? AND MATCH(content) AGAINST(? IN NATURAL LANGUAGE MODE)>0
      ORDER BY MATCH(content) AGAINST(? IN NATURAL LANGUAGE MODE) DESC,passage_id ASC LIMIT 64
    ), weighted AS (
      SELECT passage_id,1.0/(60+position) AS weight FROM dense_candidates
      UNION ALL SELECT passage_id,1.0/(60+position) FROM keyword_candidates
    ), ranked AS (SELECT passage_id,SUM(weight) AS score FROM weighted GROUP BY passage_id)
    SELECT p.passage_id,p.doc_id,p.title,p.chunk_index,p.content,r.score,
      l2_distance(p.embedding,?) AS distance,MATCH(p.content) AGAINST(? IN NATURAL LANGUAGE MODE) AS keyword_score
    FROM ranked r JOIN cv_passages p ON p.passage_id=r.passage_id AND p.collection_id=?
    ORDER BY r.score DESC,p.passage_id ASC LIMIT ?) cv_results
    ORDER BY score DESC,passage_id ASC`,
    params: [literal, collection, literal, query, collection, query, query, literal, query, collection, topk],
  };
}
