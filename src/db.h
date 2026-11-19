// Catalog, transactions and SQL execution.
#pragma once

#include <cstdint>
#include <cstring>
#include <map>
#include <memory>
#include <optional>
#include <string>
#include <string_view>
#include <unordered_map>
#include <utility>
#include <vector>

#include "sql.h"
#include "storage.h"

namespace mvdb {

struct OutValue {
  enum Kind : uint8_t { kInt, kDouble, kString, kVector } kind = kInt;
  int64_t i = 0;
  double d = 0;
  std::string s;  // VARCHAR text or a formatted vector array.
};

struct Result {
  enum Kind : uint8_t { kOk, kAffected, kRows } kind = kOk;
  uint64_t affected = 0;
  std::vector<std::string> columns;
  std::vector<std::vector<OutValue>> rows;
};

struct VectorIndexDef {
  std::string name;
  int col = -1;
};

struct FilterBucket {
  std::vector<uint32_t> positions;  // indices into the current Table::scan
  bool sameValue = true;
};

struct Table {
  uint32_t id = 0;
  std::string name;
  std::vector<ColumnDef> cols;
  int pk = -1;
  int vecCol = -1;
  // Row payload layout: [type u8][pad x3][table id u32][BIGINT cols, 8B each]
  // [VECTOR col, 4B * dim][VARCHAR cols: u32 byte length + bytes ...]
  std::vector<uint32_t> fixedOff;  // BIGINT / VECTOR columns
  std::vector<int> varOrdinal;     // VARCHAR columns, -1 otherwise
  uint32_t varOff = 0;
  std::map<int64_t, uint64_t> rows;  // committed rows: pk -> record offset
  std::vector<VectorIndexDef> indexes;
  // Committed rows ordered by record offset, so that full scans read the log
  // sequentially. Rebuilt lazily after the committed set changes.
  mutable std::vector<std::pair<int64_t, uint64_t>> scan;
  mutable bool scanValid = false;
  uint64_t rowVersion = 0;
  // Optional equality index over committed rows, grouped by value hash.
  mutable int filterColumn = -1;
  mutable std::unordered_map<size_t, FilterBucket> filterBuckets;

  void invalidateRowCaches() {
    scanValid = false;
    ++rowVersion;
    if (filterColumn >= 0) {
      decltype(filterBuckets) empty;
      filterBuckets.swap(empty);
      filterColumn = -1;
    }
  }
};

// Read-only view of an encoded row inside the mapped log.
struct RowView {
  const uint8_t* p;
  const Table* t;

  int64_t getInt(int c) const {
    int64_t v;
    std::memcpy(&v, p + t->fixedOff[c], 8);
    return v;
  }
  const float* getVec(int c) const { return reinterpret_cast<const float*>(p + t->fixedOff[c]); }
  std::string_view getStr(int c) const {
    const uint8_t* q = p + t->varOff;
    for (int k = 0; k < t->varOrdinal[c]; ++k) {
      uint32_t n;
      std::memcpy(&n, q, 4);
      q += 4 + n;
    }
    uint32_t n;
    std::memcpy(&n, q, 4);
    return {reinterpret_cast<const char*>(q + 4), n};
  }
  int64_t pk() const { return getInt(t->pk); }
};

// A materialised column value used when building rows to write.
struct Cell {
  int64_t i = 0;
  std::string s;
  std::vector<float> v;
};

class Database {
 public:
  explicit Database(std::string dir);

  // Opens the data directory and replays the log. The database is ready once
  // this returns.
  void open();
  // Rolls back an open transaction and releases files.
  void close();

  Result execute(Statement& st);

  void setAnnMode(bool on) { annMode_ = on; }
  bool annMode() const { return annMode_; }
  bool inTransaction() const { return inTxn_; }
  size_t tableCount() const { return tables_.size(); }
  uint64_t rowCount() const;

 private:
  struct Change {
    Table* t;
    int64_t pk;
    uint64_t off;  // kDeleted for deletes
  };
  static constexpr uint64_t kDeleted = ~uint64_t{0};

  void applyRecord(uint64_t off);

  Result createTable(Statement& st);
  Result createIndex(Statement& st);
  Result dropTable(Statement& st);
  Result insert(Statement& st);
  Result update(Statement& st);
  Result remove(Statement& st);
  Result select(Statement& st);
  Result setVariable(Statement& st);
  Result begin();
  Result commit();
  Result rollback();

  void requireNoTransaction(const char* what) const;
  void commitDdl(const std::string& payload);
  void finishWrite(std::vector<Change>& changes);
  void applyCommitted(const std::vector<Change>& changes);
  void appendCommit();
  void maybeCompact();
  void compact();

  Table* findTable(std::string_view name) const;
  Table& getTable(std::string_view name) const;

  const std::map<int64_t, uint64_t>* overlayFor(const Table& t) const;
  std::optional<uint64_t> lookup(const Table& t, int64_t pk) const;
  const std::vector<std::pair<int64_t, uint64_t>>& scanList(const Table& t) const;
  struct VectorCodes {
    uint32_t tableId = 0;
    int column = -1;
    int groupColumn = -1;
    uint64_t rowVersion = 0;
    bool built = false;
    double step = 1.0;
    double maxError = 0.0;
    std::vector<uint8_t> values;
    std::vector<int> norms;
    std::vector<uint32_t> groupedPositions;
    std::unordered_map<size_t, size_t> groupStarts;
  };
  const VectorCodes& vectorCodes(const Table& t, int col, int groupColumn);
  template <class Consider>
  bool scanVectorCodes(const Table& t, int col, const std::vector<float>& query,
                       const Expr* where, uint64_t need, double& cutoff, Consider&& consider);
  VectorCodes vectorCodes_;
  template <class F>
  void forEachVisible(const Table& t, F&& f) const;
  const FilterBucket* indexedBucket(const Table& t, int col, size_t hash) const;
  template <class F>
  void forEachMatching(const Table& t, const Expr* where, F&& f) const;
  void collectMatches(const Table& t, const Expr* where, std::vector<std::pair<int64_t, uint64_t>>& out) const;

  RowView rowAt(const Table& t, uint64_t off) const { return RowView{log_.payload(off), &t}; }

  std::string dir_;
  LogFile log_;
  std::map<uint32_t, std::unique_ptr<Table>> tables_;
  uint32_t nextTableId_ = 1;
  bool annMode_ = false;

  bool inTxn_ = false;
  uint64_t txnStart_ = 0;
  // Uncommitted changes of the open transaction: table id -> pk -> offset.
  std::unordered_map<uint32_t, std::map<int64_t, uint64_t>> overlay_;
  // Vector indexes created inside the open transaction (table id, name).
  std::vector<std::pair<uint32_t, std::string>> txnIndexes_;

  uint64_t deadBytes_ = 0;
  uint64_t compactMinDead_;
};

// Parses '[1, 2.5, -3]' into float32 values. Throws invalid_vector.
void parseVectorLiteral(std::string_view s, std::vector<float>& out);
// Squared Euclidean distance, accumulated in double precision.
double l2Squared(const float* a, const float* b, uint32_t dim);
double l2Distance(const float* a, const float* b, uint32_t dim);
std::string formatVector(const float* v, uint32_t dim);

}  // namespace mvdb
