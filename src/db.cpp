#include "db.h"

#include <algorithm>
#include <cfenv>
#include <charconv>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <limits>
#include <numeric>
#include <system_error>
#include <unordered_set>

#if defined(__x86_64__) && (defined(__GNUC__) || defined(__clang__))
#include <immintrin.h>
#endif

#include "common.h"

namespace mvdb {
namespace {

constexpr uint8_t kRecCreateTable = 1;
constexpr uint8_t kRecDropTable = 2;
constexpr uint8_t kRecCreateIndex = 3;
constexpr uint8_t kRecPut = 4;
constexpr uint8_t kRecDel = 5;
constexpr uint8_t kRecCommit = 6;

constexpr size_t kSmallFilterIndexRows = 32768;

constexpr uint64_t kCommitRecordSize = 16;  // 8-byte header + 8-byte payload
constexpr uint64_t kDelRecordSize = 24;     // 8-byte header + 16-byte payload
constexpr uint64_t kDefaultCompactMinDead = 16u << 20;

uint64_t envU64(const char* name, uint64_t def) {
  const char* v = std::getenv(name);
  if (v == nullptr || *v == '\0') return def;
  char* end = nullptr;
  const unsigned long long x = std::strtoull(v, &end, 10);
  return *end == '\0' ? x : def;
}

void putU8(std::string& b, uint8_t v) { b.push_back(static_cast<char>(v)); }
void putU32(std::string& b, uint32_t v) { b.append(reinterpret_cast<const char*>(&v), 4); }
void putI64(std::string& b, int64_t v) { b.append(reinterpret_cast<const char*>(&v), 8); }
void putStr(std::string& b, std::string_view s) {
  putU32(b, static_cast<uint32_t>(s.size()));
  b.append(s.data(), s.size());
}
void putHeader(std::string& b, uint8_t type, uint32_t tableId) {
  b.clear();
  putU8(b, type);
  b.append(3, '\0');
  putU32(b, tableId);
}

struct Reader {
  const uint8_t* p;
  const uint8_t* e;
  void need(size_t n) const {
    if (static_cast<size_t>(e - p) < n) fail(ErrorKind::kIo, "corrupt log record");
  }
  uint8_t u8() {
    need(1);
    return *p++;
  }
  uint32_t u32() {
    need(4);
    uint32_t v;
    std::memcpy(&v, p, 4);
    p += 4;
    return v;
  }
  int64_t i64() {
    need(8);
    int64_t v;
    std::memcpy(&v, p, 8);
    p += 8;
    return v;
  }
  std::string str() {
    const uint32_t n = u32();
    need(n);
    std::string s(reinterpret_cast<const char*>(p), n);
    p += n;
    return s;
  }
  void skip(size_t n) {
    need(n);
    p += n;
  }
};

std::string encodeCreateTable(const Table& t) {
  std::string b;
  putHeader(b, kRecCreateTable, t.id);
  putU32(b, static_cast<uint32_t>(t.cols.size()));
  putU32(b, static_cast<uint32_t>(t.pk));
  putStr(b, t.name);
  for (const auto& c : t.cols) {
    putU8(b, static_cast<uint8_t>(c.type));
    putU32(b, c.param);
    putStr(b, c.name);
  }
  return b;
}

std::unique_ptr<Table> decodeCreateTable(const uint8_t* p, uint32_t len) {
  Reader r{p, p + len};
  r.skip(4);
  auto t = std::make_unique<Table>();
  t->id = r.u32();
  const uint32_t n = r.u32();
  t->pk = static_cast<int>(r.u32());
  t->name = r.str();
  for (uint32_t i = 0; i < n; ++i) {
    ColumnDef c;
    c.type = static_cast<ColType>(r.u8());
    c.param = r.u32();
    c.name = r.str();
    t->cols.push_back(std::move(c));
  }
  return t;
}

std::string encodeCreateIndex(const Table& t, const VectorIndexDef& idx) {
  std::string b;
  putHeader(b, kRecCreateIndex, t.id);
  putU32(b, static_cast<uint32_t>(idx.col));
  putStr(b, idx.name);
  return b;
}

void computeLayout(Table& t) {
  const size_t n = t.cols.size();
  t.fixedOff.assign(n, 0);
  t.varOrdinal.assign(n, -1);
  t.vecCol = -1;
  uint32_t off = 8;
  for (size_t c = 0; c < n; ++c) {
    if (t.cols[c].type == ColType::kBigInt) {
      t.fixedOff[c] = off;
      off += 8;
    }
  }
  for (size_t c = 0; c < n; ++c) {
    if (t.cols[c].type == ColType::kVector) {
      t.fixedOff[c] = off;
      off += 4 * t.cols[c].param;
      t.vecCol = static_cast<int>(c);
    }
  }
  int k = 0;
  for (size_t c = 0; c < n; ++c)
    if (t.cols[c].type == ColType::kVarchar) t.varOrdinal[c] = k++;
  t.varOff = off;
}

int findColumn(const Table& t, std::string_view name) {
  for (size_t i = 0; i < t.cols.size(); ++i)
    if (iequals(t.cols[i].name, name)) return static_cast<int>(i);
  return -1;
}

// ---------------------------------------------------------------------------
// Expression values

enum class VT : uint8_t { kInt, kDouble, kStr, kVec, kBool };

struct EvalVal {
  VT t = VT::kInt;
  int64_t i = 0;
  double d = 0;
  std::string_view s;
  const float* v = nullptr;
  uint32_t dim = 0;
};

VT colVT(ColType t) {
  switch (t) {
    case ColType::kBigInt: return VT::kInt;
    case ColType::kVarchar: return VT::kStr;
    case ColType::kVector: return VT::kVec;
  }
  return VT::kInt;
}

const char* vtName(VT t) {
  switch (t) {
    case VT::kInt: return "BIGINT";
    case VT::kDouble: return "DOUBLE";
    case VT::kStr: return "VARCHAR";
    case VT::kVec: return "VECTOR";
    case VT::kBool: return "BOOLEAN";
  }
  return "?";
}

bool isNumeric(VT t) { return t == VT::kInt || t == VT::kDouble; }

// Exact comparison of an integer with a double.
int compareIntDouble(int64_t i, double d) {
  if (d >= 9223372036854775808.0) return -1;
  if (d < -9223372036854775808.0) return 1;
  const double fl = std::floor(d);
  const auto fi = static_cast<int64_t>(fl);
  if (i < fi) return -1;
  if (i > fi) return 1;
  return d > fl ? -1 : 0;
}

int compareVals(const EvalVal& a, const EvalVal& b) {
  if (a.t == VT::kInt && b.t == VT::kInt) return (a.i > b.i) - (a.i < b.i);
  if (a.t == VT::kStr && b.t == VT::kStr) {
    const int c = a.s.compare(b.s);  // byte order == Unicode code point order for UTF-8
    return (c > 0) - (c < 0);
  }
  if (a.t == VT::kInt && b.t == VT::kDouble) return compareIntDouble(a.i, b.d);
  if (a.t == VT::kDouble && b.t == VT::kInt) return -compareIntDouble(b.i, a.d);
  return (a.d > b.d) - (a.d < b.d);
}

bool cmpHolds(CmpOp op, int c) {
  switch (op) {
    case CmpOp::kEq: return c == 0;
    case CmpOp::kNe: return c != 0;
    case CmpOp::kLt: return c < 0;
    case CmpOp::kLe: return c <= 0;
    case CmpOp::kGt: return c > 0;
    case CmpOp::kGe: return c >= 0;
  }
  return false;
}

CmpOp flipOp(CmpOp op) {
  switch (op) {
    case CmpOp::kLt: return CmpOp::kGt;
    case CmpOp::kLe: return CmpOp::kGe;
    case CmpOp::kGt: return CmpOp::kLt;
    case CmpOp::kGe: return CmpOp::kLe;
    default: return op;
  }
}

std::string formatFloat(float f) {
  char buf[48];
  const auto r = std::to_chars(buf, buf + sizeof(buf), f);
  return std::string(buf, r.ptr);
}

OutValue toOut(const EvalVal& v) {
  OutValue o;
  switch (v.t) {
    case VT::kInt:
    case VT::kBool:
      o.kind = OutValue::kInt;
      o.i = v.i;
      break;
    case VT::kDouble:
      o.kind = OutValue::kDouble;
      o.d = v.d;
      break;
    case VT::kStr:
      o.kind = OutValue::kString;
      o.s.assign(v.s.data(), v.s.size());
      break;
    case VT::kVec:
      o.kind = OutValue::kVector;
      o.s = formatVector(v.v, v.dim);
      break;
  }
  return o;
}

EvalVal columnVal(const RowView& r, int c) {
  EvalVal v;
  const ColumnDef& cd = r.t->cols[c];
  switch (cd.type) {
    case ColType::kBigInt:
      v.t = VT::kInt;
      v.i = r.getInt(c);
      break;
    case ColType::kVarchar:
      v.t = VT::kStr;
      v.s = r.getStr(c);
      break;
    case ColType::kVector:
      v.t = VT::kVec;
      v.v = r.getVec(c);
      v.dim = cd.param;
      break;
  }
  return v;
}

VT bind(Expr& e, const Table& t, const std::string& alias);

uint32_t bindVectorArg(Expr& e, const Table& t, const std::string& alias) {
  if (e.kind == ExprKind::kString || e.kind == ExprKind::kVectorLit) {
    parseVectorLiteral(e.sval, e.vec);
    e.asVec = true;
    return static_cast<uint32_t>(e.vec.size());
  }
  const VT vt = bind(e, t, alias);
  if (vt != VT::kVec || e.kind != ExprKind::kColumn)
    fail(ErrorKind::kTypeMismatch, "L2_DISTANCE expects VECTOR arguments");
  return t.cols[e.col].param;
}

// Resolves columns and checks types; returns the expression's type.
VT bind(Expr& e, const Table& t, const std::string& alias) {
  switch (e.kind) {
    case ExprKind::kColumn: {
      if (!e.qualifier.empty() && !iequals(e.qualifier, t.name) && !iequals(e.qualifier, alias))
        fail(ErrorKind::kColumnNotFound, "unknown column '" + e.text + "'");
      const int c = findColumn(t, e.name);
      if (c < 0) fail(ErrorKind::kColumnNotFound, "unknown column '" + e.text + "'");
      e.col = c;
      return colVT(t.cols[c].type);
    }
    case ExprKind::kInt: return VT::kInt;
    case ExprKind::kDouble: return VT::kDouble;
    case ExprKind::kString: return VT::kStr;
    case ExprKind::kVectorLit:
      parseVectorLiteral(e.sval, e.vec);
      e.asVec = true;
      return VT::kVec;
    case ExprKind::kL2: {
      const uint32_t a = bindVectorArg(*e.lhs, t, alias);
      const uint32_t b = bindVectorArg(*e.rhs, t, alias);
      if (a != b)
        fail(ErrorKind::kDimensionMismatch,
             "vector dimension mismatch: " + std::to_string(a) + " vs " + std::to_string(b));
      return VT::kDouble;
    }
    case ExprKind::kCompare: {
      const VT a = bind(*e.lhs, t, alias);
      const VT b = bind(*e.rhs, t, alias);
      if (!((isNumeric(a) && isNumeric(b)) || (a == VT::kStr && b == VT::kStr)))
        fail(ErrorKind::kTypeMismatch, std::string("cannot compare ") + vtName(a) + " with " + vtName(b));
      return VT::kBool;
    }
    case ExprKind::kAnd:
      if (bind(*e.lhs, t, alias) != VT::kBool || bind(*e.rhs, t, alias) != VT::kBool)
        fail(ErrorKind::kTypeMismatch, "AND operands must be conditions");
      return VT::kBool;
  }
  return VT::kInt;
}

bool evalCond(const Expr& e, const RowView& r);

EvalVal eval(const Expr& e, const RowView& r) {
  EvalVal v;
  switch (e.kind) {
    case ExprKind::kColumn: return columnVal(r, e.col);
    case ExprKind::kInt:
      v.t = VT::kInt;
      v.i = e.ival;
      return v;
    case ExprKind::kDouble:
      v.t = VT::kDouble;
      v.d = e.dval;
      return v;
    case ExprKind::kString:
    case ExprKind::kVectorLit:
      if (e.asVec) {
        v.t = VT::kVec;
        v.v = e.vec.data();
        v.dim = static_cast<uint32_t>(e.vec.size());
      } else {
        v.t = VT::kStr;
        v.s = e.sval;
      }
      return v;
    case ExprKind::kL2: {
      const EvalVal a = eval(*e.lhs, r);
      const EvalVal b = eval(*e.rhs, r);
      v.t = VT::kDouble;
      v.d = l2Distance(a.v, b.v, a.dim);
      return v;
    }
    case ExprKind::kCompare:
    case ExprKind::kAnd:
      v.t = VT::kBool;
      v.i = evalCond(e, r) ? 1 : 0;
      return v;
  }
  return v;
}

bool evalCond(const Expr& e, const RowView& r) {
  if (e.kind == ExprKind::kAnd) return evalCond(*e.lhs, r) && evalCond(*e.rhs, r);
  return cmpHolds(e.op, compareVals(eval(*e.lhs, r), eval(*e.rhs, r)));
}

bool findPkEquality(const Expr& e, const Table& t, int64_t* pk) {
  if (e.kind == ExprKind::kAnd) return findPkEquality(*e.lhs, t, pk) || findPkEquality(*e.rhs, t, pk);
  if (e.kind != ExprKind::kCompare || e.op != CmpOp::kEq) return false;
  const Expr* col = e.lhs.get();
  const Expr* lit = e.rhs.get();
  if (col->kind != ExprKind::kColumn) std::swap(col, lit);
  if (col->kind == ExprKind::kColumn && col->col == t.pk && lit->kind == ExprKind::kInt) {
    *pk = lit->ival;
    return true;
  }
  return false;
}

// WHERE clauses made only of `column op literal` terms joined by AND are
// evaluated without going through the generic expression evaluator.
struct FastPred {
  int col = -1;
  CmpOp op = CmpOp::kEq;
  bool isStr = false;
  bool isDouble = false;
  int64_t i = 0;
  double d = 0;
  std::string s;
};

bool compilePreds(const Expr& e, const Table& t, std::vector<FastPred>& out) {
  if (e.kind == ExprKind::kAnd) return compilePreds(*e.lhs, t, out) && compilePreds(*e.rhs, t, out);
  if (e.kind != ExprKind::kCompare) return false;
  const Expr* col = e.lhs.get();
  const Expr* lit = e.rhs.get();
  CmpOp op = e.op;
  if (col->kind != ExprKind::kColumn) {
    std::swap(col, lit);
    op = flipOp(op);
  }
  if (col->kind != ExprKind::kColumn) return false;
  FastPred p;
  p.col = col->col;
  p.op = op;
  switch (t.cols[col->col].type) {
    case ColType::kBigInt:
      if (lit->kind == ExprKind::kInt) {
        p.i = lit->ival;
      } else if (lit->kind == ExprKind::kDouble) {
        p.isDouble = true;
        p.d = lit->dval;
      } else {
        return false;
      }
      break;
    case ColType::kVarchar:
      if (lit->kind != ExprKind::kString || lit->asVec) return false;
      p.isStr = true;
      p.s = lit->sval;
      break;
    case ColType::kVector: return false;
  }
  out.push_back(std::move(p));
  return true;
}

class Filter {
 public:
  Filter(const Expr* where, const Table& t) : where_(where) {
    if (where_ != nullptr) fast_ = compilePreds(*where_, t, preds_);
  }

  const FastPred* equality(int primaryKey) const {
    if (fast_) {
      for (const auto& pred : preds_) {
        if (pred.op == CmpOp::kEq && !pred.isDouble && pred.col != primaryKey) return &pred;
      }
    }
    return nullptr;
  }

  bool hasSinglePredicate() const { return preds_.size() == 1; }

  bool matches(const RowView& r) const {
    if (where_ == nullptr) return true;
    if (!fast_) return evalCond(*where_, r);
    for (const FastPred& p : preds_) {
      int c;
      if (p.isStr) {
        const std::string_view v = r.getStr(p.col);
        if (p.op == CmpOp::kEq || p.op == CmpOp::kNe) {
          const bool eq = v.size() == p.s.size() && std::memcmp(v.data(), p.s.data(), v.size()) == 0;
          if (eq != (p.op == CmpOp::kEq)) return false;
          continue;
        }
        c = v.compare(p.s);
        c = (c > 0) - (c < 0);
      } else {
        const int64_t v = r.getInt(p.col);
        c = p.isDouble ? compareIntDouble(v, p.d) : (v > p.i) - (v < p.i);
      }
      if (!cmpHolds(p.op, c)) return false;
    }
    return true;
  }

 private:
  const Expr* where_;
  bool fast_ = false;
  std::vector<FastPred> preds_;
};

void assignLiteral(Cell& cell, const Expr& e, const ColumnDef& col) {
  if (e.kind != ExprKind::kInt && e.kind != ExprKind::kDouble && e.kind != ExprKind::kString &&
      e.kind != ExprKind::kVectorLit)
    fail(ErrorKind::kUnsupported, "only literal values are supported for column '" + col.name + "'");
  switch (col.type) {
    case ColType::kBigInt:
      if (e.kind != ExprKind::kInt) fail(ErrorKind::kTypeMismatch, "column '" + col.name + "' expects a BIGINT value");
      cell.i = e.ival;
      break;
    case ColType::kVarchar:
      if (e.kind != ExprKind::kString)
        fail(ErrorKind::kTypeMismatch, "column '" + col.name + "' expects a VARCHAR value");
      if (utf8Length(e.sval) > col.param)
        fail(ErrorKind::kValueTooLong, "value too long for column '" + col.name + "'");
      cell.s = e.sval;
      break;
    case ColType::kVector:
      if (e.kind != ExprKind::kString && e.kind != ExprKind::kVectorLit)
        fail(ErrorKind::kTypeMismatch, "column '" + col.name + "' expects a VECTOR value");
      parseVectorLiteral(e.sval, cell.v);
      if (cell.v.size() != col.param)
        fail(ErrorKind::kDimensionMismatch, "column '" + col.name + "' expects " + std::to_string(col.param) +
                                                " dimensions, got " + std::to_string(cell.v.size()));
      break;
  }
}

void encodeRow(const Table& t, const std::vector<Cell>& cells, std::string& out) {
  out.assign(t.varOff, '\0');
  out[0] = static_cast<char>(kRecPut);
  std::memcpy(&out[4], &t.id, 4);
  for (size_t c = 0; c < t.cols.size(); ++c) {
    if (t.cols[c].type == ColType::kBigInt) {
      std::memcpy(&out[t.fixedOff[c]], &cells[c].i, 8);
    } else if (t.cols[c].type == ColType::kVector) {
      std::memcpy(&out[t.fixedOff[c]], cells[c].v.data(), 4 * static_cast<size_t>(t.cols[c].param));
    }
  }
  for (size_t c = 0; c < t.cols.size(); ++c)
    if (t.cols[c].type == ColType::kVarchar) putStr(out, cells[c].s);
}

std::vector<Cell> decodeRow(const RowView& r) {
  std::vector<Cell> cells(r.t->cols.size());
  for (size_t c = 0; c < cells.size(); ++c) {
    const ColumnDef& cd = r.t->cols[c];
    const int ci = static_cast<int>(c);
    switch (cd.type) {
      case ColType::kBigInt: cells[c].i = r.getInt(ci); break;
      case ColType::kVarchar: cells[c].s = std::string(r.getStr(ci)); break;
      case ColType::kVector: {
        const float* v = r.getVec(ci);
        cells[c].v.assign(v, v + cd.param);
        break;
      }
    }
  }
  return cells;
}

std::string lower(std::string s) {
  for (char& c : s)
    if (c >= 'A' && c <= 'Z') c = static_cast<char>(c + 32);
  return s;
}

}  // namespace

// ---------------------------------------------------------------------------
// Vector helpers

void parseVectorLiteral(std::string_view s, std::vector<float>& out) {
  out.clear();
  const char* p = s.data();
  const char* const e = p + s.size();
  auto isWs = [](char c) { return c == ' ' || c == '\t' || c == '\n' || c == '\r'; };
  auto skipWs = [&] {
    while (p < e && isWs(*p)) ++p;
  };
  auto bad = [](const std::string& why) { fail(ErrorKind::kInvalidVector, "invalid vector literal: " + why); };
  // Smallest magnitude that rounds to infinity when converted to float32.
  constexpr double kFloatOverflow = 0x1.ffffffp+127;
  constexpr double powersOfTen[] = {
      1e0, 1e1, 1e2, 1e3, 1e4, 1e5, 1e6, 1e7, 1e8, 1e9, 1e10, 1e11,
      1e12, 1e13, 1e14, 1e15, 1e16, 1e17, 1e18, 1e19, 1e20, 1e21, 1e22,
  };
  const bool nearest = std::fegetround() == FE_TONEAREST;
  auto shortDecimal = [&](double& value) {
#if defined(__BYTE_ORDER__) && __BYTE_ORDER__ == __ORDER_LITTLE_ENDIAN__
    const char* cursor = p;
    const bool negative = *cursor == '-';
    if (negative || *cursor == '+') ++cursor;
    if (e - cursor < 10 || static_cast<unsigned char>(cursor[0] - '0') > 9 || cursor[1] != '.')
      return false;
    const unsigned whole = cursor[0] - '0';
    cursor += 2;
    uint64_t word;
    std::memcpy(&word, cursor, 8);
    const uint64_t nonDigits =
        (word | (word + 0x4646464646464646) | (word - 0x3030303030303030)) & 0x8080808080808080;
    if (nonDigits == 0) return false;
    const unsigned digits = __builtin_ctzll(nonDigits) / 8;
    if (digits == 0) return false;
    const char delimiter = cursor[digits];
    if (delimiter != ',' && delimiter != ']' && !isWs(delimiter)) return false;
    word = (word << ((8 - digits) * 8)) & 0x0f0f0f0f0f0f0f0f;
    constexpr uint64_t pairs = 0x00ff00ff00ff00ff;
    constexpr uint64_t groups = 0x0000ffff0000ffff;
    word = (word & pairs) * 10 + ((word >> 8) & pairs);
    word = (word & groups) * 100 + ((word >> 16) & groups);
    const uint64_t fraction = (word & 0xffff) * 10000 + (word >> 32);
    const double power = powersOfTen[digits];
    // Both operands are exact integers. The division performs the same
    // correctly rounded double conversion before the float32 cast.
    value = (static_cast<double>(whole) * power + static_cast<double>(fraction)) / power;
    if (negative) value = -value;
    p = cursor + digits;
    return true;
#else
    (void)value;
    return false;
#endif
  };
  skipWs();
  if (p >= e || *p != '[') bad("expected '['");
  ++p;
  skipWs();
  if (p < e && *p == ']') {
    ++p;
  } else {
    for (;;) {
      skipWs();
      const char* b = p;
      double d = 0;
      if (p == e || !nearest || !shortDecimal(d)) {
        while (p < e && *p != ',' && *p != ']' && !isWs(*p)) ++p;
        if (b == p) bad("empty element");
        const char* nb = b;
        if (*nb == '+' && p - nb > 1 && nb[1] != '-' && nb[1] != '+') ++nb;
        const auto r = std::from_chars(nb, p, d);
        auto token = [&] { return std::string(b, p); };
        if (r.ptr != p || (r.ec != std::errc() && r.ec != std::errc::result_out_of_range))
          bad("'" + token() + "' is not a number");
        if (r.ec == std::errc::result_out_of_range) d = std::strtod(token().c_str(), nullptr);
        if (!std::isfinite(d) || std::fabs(d) >= kFloatOverflow)
          bad("'" + token() + "' is not a finite float32 value");
      }
      out.push_back(static_cast<float>(d));
      skipWs();
      if (p < e && *p == ',') {
        ++p;
        continue;
      }
      if (p < e && *p == ']') {
        ++p;
        break;
      }
      bad("expected ',' or ']'");
    }
  }
  skipWs();
  if (p != e) bad("trailing characters");
}

#if defined(__GNUC__) && !defined(__clang__) && defined(__x86_64__) && defined(__linux__)
#define MVDB_TARGET_CLONES __attribute__((target_clones("avx2", "default")))
#else
#define MVDB_TARGET_CLONES
#endif

namespace {

// Eight independent accumulators keep the summation order fixed while allowing
// SIMD. TopK prepares the query in double once, avoiding repeated conversion for
// every stored vector. Both probe types use the same arithmetic and reduction.
template <class Probe>
inline double squaredDistance(const float* a, const Probe* b, uint32_t dim) {
  double s[8] = {0, 0, 0, 0, 0, 0, 0, 0};
  uint32_t i = 0;
  for (; i + 8 <= dim; i += 8) {
    for (int j = 0; j < 8; ++j) {
      const double d = static_cast<double>(a[i + j]) - static_cast<double>(b[i + j]);
      s[j] += d * d;
    }
  }
  double tail = 0;
  for (; i < dim; ++i) {
    const double d = static_cast<double>(a[i]) - static_cast<double>(b[i]);
    tail += d * d;
  }
  return (((s[0] + s[4]) + (s[1] + s[5])) + ((s[2] + s[6]) + (s[3] + s[7]))) + tail;
}

MVDB_TARGET_CLONES
double preparedDistance(const float* a, const double* b, uint32_t dim) { return squaredDistance(a, b, dim); }

template <class Byte>
int encodeVector(const float* vector, uint32_t dim, double inverseStep, Byte* code, int bias, double& error2) {
  int norm = 0;
  error2 = 0.0;
  for (uint32_t i = 0; i < dim; ++i) {
    const double scaled = static_cast<double>(vector[i]) * inverseStep;
    if (scaled < -64.0 || scaled > 64.0) return -1;
    const int value = std::clamp(static_cast<int>(scaled + std::copysign(0.5, scaled)), -63, 63);
    code[i] = static_cast<Byte>(value + bias);
    norm += value * value;
    const double residual = scaled - value;
    error2 += residual * residual;
  }
  return norm;
}

#if defined(__x86_64__) && (defined(__GNUC__) || defined(__clang__))
__attribute__((target("avx512f")))
double preparedDistanceWide(const float* row, const double* query, uint32_t dim) {
  __m512d accum = _mm512_setzero_pd();
  uint32_t i = 0;
  for (; i + 8 <= dim; i += 8) {
    const auto value = _mm512_cvtps_pd(_mm256_loadu_ps(row + i));
    const auto delta = _mm512_sub_pd(value, _mm512_loadu_pd(query + i));
    accum = _mm512_add_pd(accum, _mm512_mul_pd(delta, delta));
  }
  double lanes[8];
  _mm512_storeu_pd(lanes, accum);
  double tail = 0.0;
  for (; i < dim; ++i) {
    const double delta = static_cast<double>(row[i]) - query[i];
    tail += delta * delta;
  }
  // Use the same lane order and reduction as squaredDistance.
  return (((lanes[0] + lanes[4]) + (lanes[1] + lanes[5])) +
           ((lanes[2] + lanes[6]) + (lanes[3] + lanes[7]))) + tail;
}

bool canScreenDistance(uint32_t dim) {
#if !defined(__AVX2__)
  if (!__builtin_cpu_supports("avx2")) return false;
#endif
  constexpr unsigned fpMode = _MM_FLUSH_ZERO_MASK | _MM_DENORMALS_ZERO_MASK | _MM_ROUND_MASK;
  return dim >= 64 && dim <= 2048 && dim % 8 == 0 && (_mm_getcsr() & fpMode) == 0;
}

__attribute__((target("avx2")))
float screenSquaredDistance(const float* a, const float* b, uint32_t dim) {
  __m256 first = _mm256_setzero_ps();
  __m256 second = _mm256_setzero_ps();
  uint32_t i = 0;
  for (; i + 16 <= dim; i += 16) {
    const __m256 diff0 = _mm256_sub_ps(_mm256_loadu_ps(a + i), _mm256_loadu_ps(b + i));
    const __m256 diff1 = _mm256_sub_ps(_mm256_loadu_ps(a + i + 8), _mm256_loadu_ps(b + i + 8));
    first = _mm256_add_ps(first, _mm256_mul_ps(diff0, diff0));
    second = _mm256_add_ps(second, _mm256_mul_ps(diff1, diff1));
  }
  if (i < dim) {
    const __m256 diff = _mm256_sub_ps(_mm256_loadu_ps(a + i), _mm256_loadu_ps(b + i));
    first = _mm256_add_ps(first, _mm256_mul_ps(diff, diff));
  }
  const __m256 sum = _mm256_add_ps(first, second);
  float s[8];
  _mm256_storeu_ps(s, sum);
  return ((s[0] + s[4]) + (s[1] + s[5])) + ((s[2] + s[6]) + (s[3] + s[7]));
}

// Each lane contains four coordinates from one candidate. Stored codes
// add 64 so paired products remain within the signed 16-bit range.
__attribute__((target("avx512f,avx512bw")))
uint32_t survivingCodes(const uint8_t* block, const int* norms, const int32_t* probe,
                        uint32_t dim, int queryTerm, int cutoff) {
  const __m512i ones = _mm512_set1_epi16(1);
  __m512i total0 = _mm512_setzero_si512();
  __m512i total1 = _mm512_setzero_si512();
  for (uint32_t i = 0; i < dim / 4; i += 4) {
    const auto p0 = _mm512_maddubs_epi16(_mm512_loadu_si512(block + (i + 0) * 64), _mm512_set1_epi32(probe[i + 0]));
    const auto p1 = _mm512_maddubs_epi16(_mm512_loadu_si512(block + (i + 1) * 64), _mm512_set1_epi32(probe[i + 1]));
    const auto p2 = _mm512_maddubs_epi16(_mm512_loadu_si512(block + (i + 2) * 64), _mm512_set1_epi32(probe[i + 2]));
    const auto p3 = _mm512_maddubs_epi16(_mm512_loadu_si512(block + (i + 3) * 64), _mm512_set1_epi32(probe[i + 3]));
    // A sum of four products fits in signed 16 bits (4 * 127 * 63).
    total0 = _mm512_add_epi32(total0, _mm512_madd_epi16(_mm512_add_epi16(p0, p1), ones));
    total1 = _mm512_add_epi32(total1, _mm512_madd_epi16(_mm512_add_epi16(p2, p3), ones));
  }
  const __m512i total = _mm512_add_epi32(total0, total1);
  const __m512i rowNorms = _mm512_loadu_si512(norms);
  const __m512i d2 = _mm512_sub_epi32(_mm512_add_epi32(rowNorms, _mm512_set1_epi32(queryTerm)),
                                    _mm512_slli_epi32(total, 1));
  return _mm512_cmple_epi32_mask(d2, _mm512_set1_epi32(cutoff)) |
         _mm512_cmplt_epi32_mask(rowNorms, _mm512_setzero_si512());
}

__attribute__((target("avx512f,avx512bw")))
void survivingCodeBatch(const uint8_t* block, const int* norms, const int32_t* probe,
                        uint32_t dim, int queryTerm, int cutoff, size_t blocks, uint16_t* masks) {
  for (size_t i = 0; i < blocks; ++i) {
    masks[i] = static_cast<uint16_t>(survivingCodes(block + i * 16 * dim, norms + i * 16,
                                                  probe, dim, queryTerm, cutoff));
  }
}

__attribute__((target("avx512f,fma")))
float screenSquaredDistanceWide(const float* a, const float* b, uint32_t dim) {
  __m512 first = _mm512_setzero_ps();
  __m512 second = _mm512_setzero_ps();
  __m512 third = _mm512_setzero_ps();
  __m512 fourth = _mm512_setzero_ps();
  uint32_t i = 0;
  for (; i + 64 <= dim; i += 64) {
    const __m512 d0 = _mm512_sub_ps(_mm512_loadu_ps(a + i), _mm512_loadu_ps(b + i));
    const __m512 d1 = _mm512_sub_ps(_mm512_loadu_ps(a + i + 16), _mm512_loadu_ps(b + i + 16));
    const __m512 d2 = _mm512_sub_ps(_mm512_loadu_ps(a + i + 32), _mm512_loadu_ps(b + i + 32));
    const __m512 d3 = _mm512_sub_ps(_mm512_loadu_ps(a + i + 48), _mm512_loadu_ps(b + i + 48));
    first = _mm512_fmadd_ps(d0, d0, first);
    second = _mm512_fmadd_ps(d1, d1, second);
    third = _mm512_fmadd_ps(d2, d2, third);
    fourth = _mm512_fmadd_ps(d3, d3, fourth);
  }
  for (; i < dim; i += 16) {
    const __m512 delta = _mm512_sub_ps(_mm512_loadu_ps(a + i), _mm512_loadu_ps(b + i));
    first = _mm512_fmadd_ps(delta, delta, first);
  }
  return _mm512_reduce_add_ps(_mm512_add_ps(_mm512_add_ps(first, second), _mm512_add_ps(third, fourth)));
}

float screenCutoff(double cutoff, uint32_t dim) {
  // The float subtraction, square and at most dim additions contribute
  // relative rounding error. At these dimensions 4*dim*epsilon bounds
  // the combined float and double error. The additive margin covers
  // rounded subnormal squares. Round the resulting bound upward.
  const double steps = 4.0 * dim;
  const double upper = cutoff * (1.0 + steps * std::numeric_limits<float>::epsilon()) +
                       steps * std::numeric_limits<float>::min();
  const float inf = std::numeric_limits<float>::infinity();
  if (upper >= std::numeric_limits<float>::max()) return inf;
  return std::nextafter(static_cast<float>(upper), inf);
}
#endif

}  // namespace

MVDB_TARGET_CLONES
double l2Squared(const float* a, const float* b, uint32_t dim) { return squaredDistance(a, b, dim); }

double l2Distance(const float* a, const float* b, uint32_t dim) { return std::sqrt(l2Squared(a, b, dim)); }

std::string formatVector(const float* v, uint32_t dim) {
  std::string s = "[";
  for (uint32_t i = 0; i < dim; ++i) {
    if (i) s += ',';
    s += formatFloat(v[i]);
  }
  s += ']';
  return s;
}

// ---------------------------------------------------------------------------
// Open / recovery

Database::Database(std::string dir)
    : dir_(std::move(dir)), compactMinDead_(envU64("MVDB_COMPACT_MIN_DEAD", kDefaultCompactMinDead)) {}

uint64_t Database::rowCount() const {
  uint64_t n = 0;
  for (const auto& kv : tables_) n += kv.second->rows.size();
  return n;
}

void Database::open() {
  log_.open(dir_);
  std::vector<uint64_t> pending;
  uint64_t committedEnd = LogFile::kHeaderSize;
  log_.scan([&](uint64_t off, const uint8_t* p, uint32_t len) {
    if (p[0] == kRecCommit) {
      for (uint64_t o : pending) applyRecord(o);
      pending.clear();
      committedEnd = off + LogFile::recordSize(len);
      deadBytes_ += LogFile::recordSize(len);
    } else {
      pending.push_back(off);
    }
  });
  // Drop the uncommitted (or torn) tail. Recovery is idempotent: a crash at
  // any point before this leaves the file as it was.
  log_.truncate(committedEnd);
  maybeCompact();
}

void Database::close() {
  if (inTxn_) rollback();
  log_.close();
}

void Database::applyRecord(uint64_t off) {
  const uint8_t* p = log_.payload(off);
  const uint32_t len = log_.payloadLen(off);
  Reader r{p, p + len};
  const uint8_t type = r.u8();
  r.skip(3);
  switch (type) {
    case kRecCreateTable: {
      auto t = decodeCreateTable(p, len);
      computeLayout(*t);
      nextTableId_ = std::max(nextTableId_, t->id + 1);
      const uint32_t id = t->id;
      tables_[id] = std::move(t);
      break;
    }
    case kRecDropTable: {
      const uint32_t id = r.u32();
      auto it = tables_.find(id);
      if (it != tables_.end()) {
        for (const auto& kv : it->second->rows) deadBytes_ += log_.recordSizeAt(kv.second);
        tables_.erase(it);
      }
      deadBytes_ += LogFile::recordSize(len);
      break;
    }
    case kRecCreateIndex: {
      const uint32_t id = r.u32();
      VectorIndexDef d;
      d.col = static_cast<int>(r.u32());
      d.name = r.str();
      auto it = tables_.find(id);
      if (it == tables_.end()) fail(ErrorKind::kIo, "corrupt log: index for unknown table");
      it->second->indexes.push_back(std::move(d));
      break;
    }
    case kRecPut: {
      const uint32_t id = r.u32();
      auto it = tables_.find(id);
      if (it == tables_.end()) fail(ErrorKind::kIo, "corrupt log: row for unknown table");
      Table& t = *it->second;
      const int64_t pk = RowView{p, &t}.pk();
      auto [pos, inserted] = t.rows.try_emplace(pk, off);
      if (!inserted) {
        deadBytes_ += log_.recordSizeAt(pos->second);
        pos->second = off;
      }
      t.invalidateRowCaches();
      break;
    }
    case kRecDel: {
      const uint32_t id = r.u32();
      const int64_t pk = r.i64();
      auto it = tables_.find(id);
      if (it == tables_.end()) fail(ErrorKind::kIo, "corrupt log: delete for unknown table");
      auto pos = it->second->rows.find(pk);
      if (pos != it->second->rows.end()) {
        deadBytes_ += log_.recordSizeAt(pos->second);
        it->second->rows.erase(pos);
        it->second->invalidateRowCaches();
      }
      deadBytes_ += LogFile::recordSize(len);
      break;
    }
    default:
      fail(ErrorKind::kIo, "corrupt log: unknown record type " + std::to_string(type));
  }
}

// ---------------------------------------------------------------------------
// Dispatch

Result Database::execute(Statement& st) {
  Result r;
  switch (st.kind) {
    case StmtKind::kCreateTable: r = createTable(st); break;
    case StmtKind::kCreateIndex: r = createIndex(st); break;
    case StmtKind::kDropTable: r = dropTable(st); break;
    case StmtKind::kInsert: r = insert(st); break;
    case StmtKind::kSelect: return select(st);
    case StmtKind::kUpdate: r = update(st); break;
    case StmtKind::kDelete: r = remove(st); break;
    case StmtKind::kBegin: return begin();
    case StmtKind::kCommit: r = commit(); break;
    case StmtKind::kRollback: return rollback();
    case StmtKind::kSet: return setVariable(st);
  }
  maybeCompact();
  return r;
}

Result Database::setVariable(Statement& st) {
  const std::string name = lower(st.setName);
  const std::string value = lower(st.setValue);
  if (name.find("mode") != std::string::npos) {
    if (value == "ann" || value == "approx" || value == "approximate") {
      annMode_ = true;
      return {};
    }
    if (value == "exact") {
      annMode_ = false;
      return {};
    }
    fail(ErrorKind::kUnsupported, "unknown search mode '" + st.setValue + "'");
  }
  fail(ErrorKind::kUnsupported, "unsupported variable '" + st.setName + "'");
}

// ---------------------------------------------------------------------------
// Catalog

Table* Database::findTable(std::string_view name) const {
  for (const auto& kv : tables_)
    if (iequals(kv.second->name, name)) return kv.second.get();
  return nullptr;
}

Table& Database::getTable(std::string_view name) const {
  Table* t = findTable(name);
  if (t == nullptr) fail(ErrorKind::kTableNotFound, "table '" + std::string(name) + "' doesn't exist");
  return *t;
}

void Database::requireNoTransaction(const char* what) const {
  if (inTxn_) fail(ErrorKind::kTransaction, std::string(what) + " is not allowed inside an explicit transaction");
}

void Database::appendCommit() {
  const uint8_t rec[8] = {kRecCommit, 0, 0, 0, 0, 0, 0, 0};
  log_.append(rec, sizeof(rec));
  deadBytes_ += kCommitRecordSize;
}

void Database::commitDdl(const std::string& payload) {
  const uint64_t start = log_.end();
  try {
    log_.append(payload.data(), static_cast<uint32_t>(payload.size()));
    appendCommit();
    log_.sync();
  } catch (...) {
    log_.truncate(start);
    throw;
  }
}

Result Database::createTable(Statement& st) {
  requireNoTransaction("CREATE TABLE");
  if (findTable(st.table) != nullptr) {
    if (st.ifNotExists) return {};
    fail(ErrorKind::kTableExists, "table '" + st.table + "' already exists");
  }
  auto t = std::make_unique<Table>();
  t->name = st.table;
  t->cols = st.columns;
  for (size_t i = 0; i < t->cols.size(); ++i)
    for (size_t j = 0; j < i; ++j)
      if (iequals(t->cols[i].name, t->cols[j].name))
        fail(ErrorKind::kDuplicateColumn, "duplicate column name '" + t->cols[i].name + "'");
  int vectors = 0;
  for (const auto& c : t->cols) vectors += c.type == ColType::kVector;
  if (vectors > 1) fail(ErrorKind::kInvalidSchema, "a table can have at most one VECTOR column");
  t->pk = findColumn(*t, st.pkName);
  if (t->pk < 0) fail(ErrorKind::kColumnNotFound, "primary key column '" + st.pkName + "' doesn't exist");
  if (t->cols[t->pk].type != ColType::kBigInt) fail(ErrorKind::kInvalidSchema, "primary key must be a BIGINT column");
  for (const auto& ii : st.inlineIndexes) {
    const int c = findColumn(*t, ii.column);
    if (c < 0) fail(ErrorKind::kColumnNotFound, "column '" + ii.column + "' doesn't exist");
    if (t->cols[c].type != ColType::kVector)
      fail(ErrorKind::kInvalidSchema, "vector index requires a VECTOR column");
    for (const auto& d : t->indexes)
      if (iequals(d.name, ii.name)) fail(ErrorKind::kIndexExists, "duplicate index name '" + ii.name + "'");
    t->indexes.push_back({ii.name, c});
  }
  t->id = nextTableId_;
  computeLayout(*t);

  const uint64_t start = log_.end();
  try {
    std::string payload = encodeCreateTable(*t);
    log_.append(payload.data(), static_cast<uint32_t>(payload.size()));
    for (const auto& d : t->indexes) {
      payload = encodeCreateIndex(*t, d);
      log_.append(payload.data(), static_cast<uint32_t>(payload.size()));
    }
    appendCommit();
    log_.sync();
  } catch (...) {
    log_.truncate(start);
    throw;
  }
  ++nextTableId_;
  const uint32_t id = t->id;
  tables_[id] = std::move(t);
  return {};
}

Result Database::createIndex(Statement& st) {
  Table& t = getTable(st.table);
  const int c = findColumn(t, st.indexColumn);
  if (c < 0) fail(ErrorKind::kColumnNotFound, "column '" + st.indexColumn + "' doesn't exist");
  if (t.cols[c].type != ColType::kVector) fail(ErrorKind::kInvalidSchema, "vector index requires a VECTOR column");
  for (const auto& d : t.indexes)
    if (iequals(d.name, st.indexName)) fail(ErrorKind::kIndexExists, "duplicate index name '" + st.indexName + "'");
  VectorIndexDef d{st.indexName, c};
  const std::string payload = encodeCreateIndex(t, d);
  if (inTxn_) {
    // Becomes durable with the transaction's commit record.
    const uint64_t start = log_.end();
    try {
      log_.append(payload.data(), static_cast<uint32_t>(payload.size()));
    } catch (...) {
      log_.truncate(start);
      throw;
    }
    txnIndexes_.emplace_back(t.id, d.name);
  } else {
    commitDdl(payload);
  }
  t.indexes.push_back(std::move(d));
  return {};
}

Result Database::dropTable(Statement& st) {
  requireNoTransaction("DROP TABLE");
  Table* t = findTable(st.table);
  if (t == nullptr) {
    if (st.ifExists) return {};
    fail(ErrorKind::kTableNotFound, "table '" + st.table + "' doesn't exist");
  }
  std::string payload;
  putHeader(payload, kRecDropTable, t->id);
  commitDdl(payload);
  for (const auto& kv : t->rows) deadBytes_ += log_.recordSizeAt(kv.second);
  deadBytes_ += LogFile::recordSize(static_cast<uint32_t>(payload.size()));
  tables_.erase(t->id);
  return {};
}

// ---------------------------------------------------------------------------
// Visibility

const std::map<int64_t, uint64_t>* Database::overlayFor(const Table& t) const {
  if (!inTxn_) return nullptr;
  auto it = overlay_.find(t.id);
  return it == overlay_.end() ? nullptr : &it->second;
}

std::optional<uint64_t> Database::lookup(const Table& t, int64_t pk) const {
  if (const auto* ov = overlayFor(t)) {
    auto it = ov->find(pk);
    if (it != ov->end()) {
      if (it->second == kDeleted) return std::nullopt;
      return it->second;
    }
  }
  auto it = t.rows.find(pk);
  if (it == t.rows.end()) return std::nullopt;
  return it->second;
}

const std::vector<std::pair<int64_t, uint64_t>>& Database::scanList(const Table& t) const {
  if (!t.scanValid) {
    t.scan.assign(t.rows.begin(), t.rows.end());
    const auto byOffset = [](const auto& a, const auto& b) { return a.second < b.second; };
    const auto end = t.scan.end();
    const auto split = std::is_sorted_until(t.scan.begin(), end, byOffset);
    if (split != end) {
      // Appends in primary-key order followed by a small update often
      // leave two sorted ranges. Merge those with bounded scratch space.
      constexpr std::ptrdiff_t maxSmallRun = 64;
      if (std::min(split - t.scan.begin(), end - split) <= maxSmallRun && std::is_sorted(split, end, byOffset))
        std::inplace_merge(t.scan.begin(), split, end, byOffset);
      else
        std::sort(t.scan.begin(), end, byOffset);
    }
    t.scanValid = true;
  }
  return t.scan;
}

const Database::VectorCodes& Database::vectorCodes(const Table& t, int col, int groupColumn) {
  if (vectorCodes_.built && vectorCodes_.tableId == t.id && vectorCodes_.column == col &&
      vectorCodes_.rowVersion == t.rowVersion &&
      (groupColumn < 0 || vectorCodes_.groupColumn == groupColumn || vectorCodes_.values.empty()))
    return vectorCodes_;
  vectorCodes_ = {};
  const auto& scan = scanList(t);
  const uint32_t dim = t.cols[col].param;
  const size_t samples = std::min<size_t>(scan.size(), 32);
  double maxima[32];
  double scale = 0.0;
  for (size_t i = 0; i < samples; ++i) {
    const float* v = rowAt(t, scan[i * scan.size() / samples].second).getVec(col);
    double maxAbs = 0.0;
    for (uint32_t j = 0; j < dim; ++j) maxAbs = std::max(maxAbs, std::fabs(static_cast<double>(v[j])));
    maxima[i] = maxAbs;
    scale = std::max(scale, maxAbs);
  }
  int exponent = 0;
  std::frexp(scale, &exponent);
  VectorCodes codes;
  codes.step = scale == 0.0 ? 1.0 : std::ldexp(1.0, exponent - 6);
  // A smaller step tightens the distance bound if nearly all sampled rows
  // fit. Rows outside the range keep their original-vector fallback.
  const double limit = 32.0 * codes.step;
  const size_t fitting = std::count_if(maxima, maxima + samples, [limit](double maxAbs) { return maxAbs <= limit; });
  if (scale != 0.0 && fitting >= samples - samples / 8) codes.step *= 0.5;
  codes.tableId = t.id;
  codes.column = col;
  codes.groupColumn = groupColumn;
  codes.rowVersion = t.rowVersion;
  codes.built = true;
  std::vector<uint8_t> first(dim);
  std::vector<uint8_t> row(dim);
  double sampleError2;
  bool haveFirst = false;
  bool varied = false;
  for (size_t i = 0; i < samples; ++i) {
    const float* v = rowAt(t, scan[i * scan.size() / samples].second).getVec(col);
    if (encodeVector(v, dim, 1.0 / codes.step, row.data(), 64, sampleError2) < 0) continue;
    if (!haveFirst) {
      first = row;
      haveFirst = true;
    } else if (row != first) {
      varied = true;
      break;
    }
  }
  if (!varied) {
    // Near-duplicate samples would pay to encode the entire table and
    // leave almost all candidates for exact verification.
    vectorCodes_ = std::move(codes);
    return vectorCodes_;
  }
  if (groupColumn >= 0) {
    // Group rows once so an equality probe reads one contiguous span of codes.
    // The unfiltered path can also scan this snapshot.
    codes.groupedPositions.reserve(scan.size());
    codes.groupStarts.reserve(t.filterBuckets.size());
    for (const auto& [hash, bucket] : t.filterBuckets) {
      codes.groupStarts.emplace(hash, codes.groupedPositions.size());
      codes.groupedPositions.insert(codes.groupedPositions.end(), bucket.positions.begin(), bucket.positions.end());
    }
  }
  const size_t padded = (scan.size() + 15) / 16 * 16;
  codes.values.resize(padded * dim);
  codes.norms.resize(padded, -1);
  double maxError2 = 0.0;
  for (size_t i = 0; i < scan.size(); ++i) {
    const size_t position = groupColumn >= 0 ? codes.groupedPositions[i] : i;
    const float* v = rowAt(t, scan[position].second).getVec(col);
    double error2;
    codes.norms[i] = encodeVector(v, dim, 1.0 / codes.step, row.data(), 64, error2);
    if (codes.norms[i] < 0) continue;
    maxError2 = std::max(maxError2, error2);
    uint8_t* dest = codes.values.data() + (i / 16) * 16 * dim + (i % 16) * 4;
    for (uint32_t j = 0; j < dim; j += 4) std::memcpy(dest + 16 * j, row.data() + j, 4);
  }
  codes.maxError = std::sqrt(maxError2);
  vectorCodes_ = std::move(codes);
  return vectorCodes_;
}

#if defined(__x86_64__) && (defined(__GNUC__) || defined(__clang__))
template <class Consider>
__attribute__((noinline))
bool Database::scanVectorCodes(const Table& t, int col, const std::vector<float>& query,
                               const Expr* where, uint64_t need, double& cutoff, Consider&& consider) {
  const uint32_t dim = t.cols[col].param;
  constexpr size_t maxCodeBytes = 6u << 20;
  if (!__builtin_cpu_supports("avx512f") || !__builtin_cpu_supports("avx512bw") ||
      dim > 512 || dim % 32 != 0 || need > 64 || t.rows.size() < 4096 ||
      t.rows.size() + 15 > maxCodeBytes / (dim + sizeof(int)))
    return false;
  const auto* overlay = overlayFor(t);
  if (overlay != nullptr && !overlay->empty()) return false;

  // A single query after each write should not pay to encode a large table.
  // Reuse the same row version on a subsequent query before allocating codes.
  if (vectorCodes_.tableId != t.id || vectorCodes_.column != col || vectorCodes_.rowVersion != t.rowVersion) {
    vectorCodes_ = {};
    vectorCodes_.tableId = t.id;
    vectorCodes_.column = col;
    vectorCodes_.rowVersion = t.rowVersion;
    return false;
  }

  int groupColumn = -1;
  size_t groupHash = 0;
  size_t first = 0;
  size_t last = t.rows.size();
  if (where != nullptr) {
    if (t.rows.size() + 15 > maxCodeBytes / (dim + sizeof(int) + sizeof(uint32_t)))
      return false;
    const Filter filter(where, t);
    const auto* pred = filter.equality(t.pk);
    if (!pred || !filter.hasSinglePredicate()) return false;
    if (vectorCodes_.tableId == t.id && vectorCodes_.column == col && vectorCodes_.rowVersion == t.rowVersion &&
        vectorCodes_.groupColumn >= 0 && vectorCodes_.groupColumn != pred->col)
      return false;
    groupHash = pred->isStr ? std::hash<std::string_view>{}(pred->s) : std::hash<int64_t>{}(pred->i);
    const auto* bucket = indexedBucket(t, pred->col, groupHash);
    if (!bucket || !bucket->sameValue || bucket->positions.size() < 512 || t.filterBuckets.size() > 128) return false;
    if (!filter.matches(rowAt(t, scanList(t)[bucket->positions.front()].second))) return true;
    groupColumn = pred->col;
    last = bucket->positions.size();
  }

  const auto& codes = vectorCodes(t, col, groupColumn);
  if (codes.values.empty()) return false;
  const auto& scan = scanList(t);
  auto codeRow = [&](size_t i) -> const auto& {
    return scan[codes.groupColumn >= 0 ? codes.groupedPositions[i] : i];
  };
  if (groupColumn >= 0) {
    first = codes.groupStarts.at(groupHash);
    last += first;
  }

  int8_t probe[512];
  double queryError2;
  const int queryNorm = encodeVector(query.data(), dim, 1.0 / codes.step, probe, 0, queryError2);
  if (queryNorm < 0) return false;
  int32_t probeWords[128];
  std::memcpy(probeWords, probe, dim);
  const int queryTerm = queryNorm + 128 * std::accumulate(probe, probe + dim, 0);

  const double errors = codes.maxError + std::sqrt(queryError2);
  const double margin = 1.0 + 16.0 * dim * std::numeric_limits<double>::epsilon();
  const int maxDistance = 126 * 126 * static_cast<int>(dim);
  const auto screen = __builtin_cpu_supports("fma") ? screenSquaredDistanceWide : screenSquaredDistance;
  const float floatInf = std::numeric_limits<float>::infinity();
  float floatBound = floatInf;
  int threshold = maxDistance;
  unsigned survivors = 0;
  const size_t firstBlock = first & ~size_t{15};
  const size_t sampleEnd = firstBlock + 256;
  uint16_t masks[4];
  size_t block = firstBlock;
  for (; block < last; block += 16) {
    if (block == sampleEnd && survivors > 192) break;
    const double previous = cutoff;
    const size_t slot = ((block - firstBlock) / 16) % 4;
    if (slot == 0) {
      const size_t blocks = std::min<size_t>(4, (last - block + 15) / 16);
      if (threshold < maxDistance) {
        survivingCodeBatch(codes.values.data() + block * dim, codes.norms.data() + block,
                           probeWords, dim, queryTerm, threshold, blocks, masks);
      } else {
        std::fill(masks, masks + blocks, uint16_t{0xffff});
      }
    }
    // A cutoff can only decrease while consuming the batch. Masks prepared
    // at the older threshold retain extra candidates for exact verification.
    uint32_t mask = masks[slot];
    if (block == firstBlock) mask &= 0xffffu << (first - firstBlock);
    if (block < sampleEnd) survivors += __builtin_popcount(mask);
    while (mask != 0) {
      const size_t i = block + __builtin_ctz(mask);
      if (i >= last) break;
      const auto [pk, off] = codeRow(i);
      const float* vector = rowAt(t, off).getVec(col);
      mask &= mask - 1;
      if (floatBound < floatInf) {
        const float approx = screen(vector, query.data(), dim);
        if (approx > floatBound && std::isfinite(approx)) continue;
      }
      consider(pk, off, vector);
    }
    if (cutoff != previous) {
      // The triangle inequality bounds loss by both residual norms.
      // Round up so the pruning decision retains equal-distance ties.
      const double upper = (std::sqrt(cutoff) / codes.step + errors) * margin;
      if (upper * upper < maxDistance) threshold = static_cast<int>(std::ceil(upper * upper));
      floatBound = screenCutoff(cutoff, dim);
    }
  }
  if (block < last) {
    float bound = screenCutoff(cutoff, dim);
    for (size_t i = block; i < last; ++i) {
      const auto [pk, off] = codeRow(i);
      const float* vector = rowAt(t, off).getVec(col);
      const float approx = screen(vector, query.data(), dim);
      if (approx > bound && std::isfinite(approx)) continue;
      const double previous = cutoff;
      consider(pk, off, vector);
      if (cutoff != previous) bound = screenCutoff(cutoff, dim);
    }
  }
  return true;
}
#endif

// Visits every row visible to the current statement, committed rows in log
// order first, then rows written by the open transaction. f returns false to
// stop early.
template <class F>
void Database::forEachVisible(const Table& t, F&& f) const {
  const auto& base = scanList(t);
  const auto* ov = overlayFor(t);
  if (ov == nullptr || ov->empty()) {
    for (const auto& kv : base)
      if (!f(kv.first, kv.second)) return;
    return;
  }
  for (const auto& kv : base) {
    if (ov->find(kv.first) != ov->end()) continue;
    if (!f(kv.first, kv.second)) return;
  }
  for (const auto& kv : *ov) {
    if (kv.second == kDeleted) continue;
    if (!f(kv.first, kv.second)) return;
  }
}

const FilterBucket* Database::indexedBucket(
    const Table& t, int col, size_t hash) const {
  // Bound the aggregate cache by the database's committed row count. Large
  // databases and tables with uncommitted changes retain the streaming scan.
  constexpr uint64_t maxIndexedRows = 131072;
  constexpr size_t maxLargeIndexValues = 4096;
  const auto* overlay = overlayFor(t);
  if ((overlay != nullptr && !overlay->empty()) || rowCount() > maxIndexedRows) return nullptr;
  const bool large = t.rows.size() > kSmallFilterIndexRows;
  // Use the first scan to prepare the row offsets. Only index a large
  // snapshot when the offsets have already survived another statement.
  if (large && !t.scanValid) return nullptr;
  if (t.filterColumn != col) {
    decltype(t.filterBuckets) buckets;
    const bool isString = t.cols[col].type == ColType::kVarchar;
    const auto& scan = scanList(t);
    for (size_t i = 0; i < scan.size(); ++i) {
      const auto view = rowAt(t, scan[i].second);
      const size_t key = isString ? std::hash<std::string_view>{}(view.getStr(col))
                                  : std::hash<int64_t>{}(view.getInt(col));
      auto& bucket = buckets[key];
      if (large && buckets.size() > maxLargeIndexValues) {
        // Cache the decision for this column and row version as well.
        decltype(t.filterBuckets) empty;
        t.filterBuckets.swap(empty);
        t.filterColumn = col;
        return nullptr;
      }
      if (bucket.sameValue && !bucket.positions.empty()) {
        const auto representative = rowAt(t, scan[bucket.positions.front()].second);
        bucket.sameValue = isString ? view.getStr(col) == representative.getStr(col)
                                    : view.getInt(col) == representative.getInt(col);
      }
      // maxIndexedRows bounds every position well within uint32_t.
      bucket.positions.push_back(static_cast<uint32_t>(i));
    }
    t.filterBuckets.swap(buckets);
    t.filterColumn = col;
  }
  if (t.filterBuckets.empty()) return nullptr;
  const auto found = t.filterBuckets.find(hash);
  static const FilterBucket empty;
  return found == t.filterBuckets.end() ? &empty : &found->second;
}

template <class F>
void Database::forEachMatching(const Table& t, const Expr* where, F&& f) const {
  int64_t pk;
  if (where != nullptr && findPkEquality(*where, t, &pk)) {
    auto off = lookup(t, pk);
    if (off && evalCond(*where, rowAt(t, *off))) f(pk, *off);
    return;
  }
  const Filter filter(where, t);
  if (const auto* pred = filter.equality(t.pk)) {
    const size_t hash = pred->isStr ? std::hash<std::string_view>{}(pred->s)
                                    : std::hash<int64_t>{}(pred->i);
    if (const auto* bucket = indexedBucket(t, pred->col, hash)) {
      if (bucket->positions.empty()) return;
      const auto& scan = scanList(t);
      if (bucket->sameValue && filter.hasSinglePredicate()) {
        // A bucket can contain one distinct value that collides with the
        // probe. Verify the representative before accepting its whole bucket.
        if (filter.matches(rowAt(t, scan[bucket->positions.front()].second))) {
          for (uint32_t position : bucket->positions) {
            const auto& [key, offset] = scan[position];
            f(key, offset);
          }
        }
      } else {
        for (uint32_t position : bucket->positions) {
          const auto& [key, offset] = scan[position];
          if (filter.matches(rowAt(t, offset))) f(key, offset);
        }
      }
      return;
    }
  }
  forEachVisible(t, [&](int64_t key, uint64_t off) {
    if (filter.matches(rowAt(t, off))) f(key, off);
    return true;
  });
}

void Database::collectMatches(const Table& t, const Expr* where,
                              std::vector<std::pair<int64_t, uint64_t>>& out) const {
  forEachMatching(t, where, [&](int64_t pk, uint64_t off) { out.emplace_back(pk, off); });
}

// ---------------------------------------------------------------------------
// DML

void Database::applyCommitted(const std::vector<Change>& changes) {
  for (const Change& ch : changes) {
    auto& rows = ch.t->rows;
    ch.t->invalidateRowCaches();
    if (ch.off == kDeleted) {
      auto it = rows.find(ch.pk);
      if (it != rows.end()) {
        deadBytes_ += log_.recordSizeAt(it->second);
        rows.erase(it);
      }
      deadBytes_ += kDelRecordSize;
    } else {
      auto [it, inserted] = rows.try_emplace(ch.pk, ch.off);
      if (!inserted) {
        deadBytes_ += log_.recordSizeAt(it->second);
        it->second = ch.off;
      }
    }
  }
}

// Autocommit: write the commit record and make it durable before the
// statement is acknowledged. Inside a transaction the records stay buffered
// (flushed before the next read or at COMMIT).
void Database::finishWrite(std::vector<Change>& changes) {
  if (changes.empty()) return;
  if (!inTxn_) {
    appendCommit();
    log_.sync();
    applyCommitted(changes);
  } else {
    for (const Change& ch : changes) overlay_[ch.t->id][ch.pk] = ch.off;
  }
}

Result Database::insert(Statement& st) {
  Table& t = getTable(st.table);
  const size_t ncols = t.cols.size();
  std::vector<size_t> src(ncols);
  size_t nvals = ncols;
  if (st.insertColumns.empty()) {
    std::iota(src.begin(), src.end(), size_t{0});
  } else {
    std::vector<int> pos(ncols, -1);
    for (size_t k = 0; k < st.insertColumns.size(); ++k) {
      const int c = findColumn(t, st.insertColumns[k]);
      if (c < 0) fail(ErrorKind::kColumnNotFound, "unknown column '" + st.insertColumns[k] + "'");
      if (pos[c] >= 0) fail(ErrorKind::kDuplicateColumn, "column '" + st.insertColumns[k] + "' specified twice");
      pos[c] = static_cast<int>(k);
    }
    for (size_t c = 0; c < ncols; ++c) {
      if (pos[c] < 0)
        fail(ErrorKind::kColumnCountMismatch,
             "column '" + t.cols[c].name + "' requires a value (NULL and DEFAULT are not supported)");
      src[c] = static_cast<size_t>(pos[c]);
    }
    nvals = st.insertColumns.size();
  }

  std::unordered_set<int64_t> seen;
  seen.reserve(st.insertRows.size());
  std::vector<Change> changes;
  changes.reserve(st.insertRows.size());
  std::vector<Cell> cells(ncols);
  std::string buf;
  const uint64_t stmtStart = log_.end();
  try {
    for (const auto& row : st.insertRows) {
      if (row.size() != nvals) fail(ErrorKind::kColumnCountMismatch, "column count doesn't match value count");
      for (size_t c = 0; c < ncols; ++c) assignLiteral(cells[c], *row[src[c]], t.cols[c]);
      const int64_t pk = cells[t.pk].i;
      if (!seen.insert(pk).second || lookup(t, pk))
        fail(ErrorKind::kDuplicateKey, "duplicate entry '" + std::to_string(pk) + "' for primary key");
      encodeRow(t, cells, buf);
      changes.push_back({&t, pk, log_.append(buf.data(), static_cast<uint32_t>(buf.size()))});
    }
    finishWrite(changes);
  } catch (...) {
    log_.truncate(stmtStart);
    throw;
  }
  Result r;
  r.kind = Result::kAffected;
  r.affected = st.insertRows.size();
  return r;
}

Result Database::update(Statement& st) {
  log_.flush();
  Table& t = getTable(st.table);
  std::vector<std::pair<int, Cell>> sets;
  for (auto& [name, expr] : st.sets) {
    const int c = findColumn(t, name);
    if (c < 0) fail(ErrorKind::kColumnNotFound, "unknown column '" + name + "'");
    if (c == t.pk) fail(ErrorKind::kUnsupported, "updating the primary key is not supported");
    sets.emplace_back(c, Cell{});
    assignLiteral(sets.back().second, *expr, t.cols[c]);
  }
  if (st.where && bind(*st.where, t, "") != VT::kBool)
    fail(ErrorKind::kTypeMismatch, "WHERE clause must be a condition");
  std::vector<std::pair<int64_t, uint64_t>> matches;
  collectMatches(t, st.where.get(), matches);

  std::vector<Change> changes;
  std::string buf;
  const uint64_t stmtStart = log_.end();
  try {
    for (const auto& [pk, off] : matches) {
      std::vector<Cell> cells = decodeRow(rowAt(t, off));
      for (const auto& [c, cell] : sets) cells[c] = cell;
      encodeRow(t, cells, buf);
      changes.push_back({&t, pk, log_.append(buf.data(), static_cast<uint32_t>(buf.size()))});
    }
    finishWrite(changes);
  } catch (...) {
    log_.truncate(stmtStart);
    throw;
  }
  Result r;
  r.kind = Result::kAffected;
  r.affected = matches.size();
  return r;
}

Result Database::remove(Statement& st) {
  log_.flush();
  Table& t = getTable(st.table);
  if (st.where && bind(*st.where, t, "") != VT::kBool)
    fail(ErrorKind::kTypeMismatch, "WHERE clause must be a condition");
  std::vector<std::pair<int64_t, uint64_t>> matches;
  collectMatches(t, st.where.get(), matches);

  std::vector<Change> changes;
  std::string buf;
  const uint64_t stmtStart = log_.end();
  try {
    for (const auto& kv : matches) {
      putHeader(buf, kRecDel, t.id);
      putI64(buf, kv.first);
      log_.append(buf.data(), static_cast<uint32_t>(buf.size()));
      changes.push_back({&t, kv.first, kDeleted});
    }
    finishWrite(changes);
  } catch (...) {
    log_.truncate(stmtStart);
    throw;
  }
  Result r;
  r.kind = Result::kAffected;
  r.affected = matches.size();
  return r;
}

// ---------------------------------------------------------------------------
// SELECT

Result Database::select(Statement& st) {
  log_.flush();
  const Table& t = getTable(st.table);
  const std::string& alias = st.tableAlias;

  struct Item {
    const Expr* expr = nullptr;
    int col = -1;
    VT type = VT::kInt;
  };
  std::vector<Item> items;
  Result res;
  res.kind = Result::kRows;
  for (auto& it : st.items) {
    if (it.star) {
      for (size_t c = 0; c < t.cols.size(); ++c) {
        items.push_back({nullptr, static_cast<int>(c), colVT(t.cols[c].type)});
        res.columns.push_back(t.cols[c].name);
      }
      continue;
    }
    const VT vt = bind(*it.expr, t, alias);
    if (vt == VT::kBool) fail(ErrorKind::kUnsupported, "boolean expressions in the select list are not supported");
    items.push_back({it.expr.get(), -1, vt});
    res.columns.push_back(it.alias.empty() ? it.label : it.alias);
  }
  if (st.where && bind(*st.where, t, alias) != VT::kBool)
    fail(ErrorKind::kTypeMismatch, "WHERE clause must be a condition");

  struct Key {
    Item item;
    bool desc;
  };
  std::vector<Key> keys;
  for (auto& o : st.orderBy) {
    Item key;
    bool resolved = false;
    if (o.expr->kind == ExprKind::kInt) {
      const int64_t pos = o.expr->ival;
      if (pos < 1 || static_cast<size_t>(pos) > items.size())
        fail(ErrorKind::kColumnNotFound, "unknown column '" + o.expr->text + "' in order clause");
      key = items[static_cast<size_t>(pos - 1)];
      resolved = true;
    } else if (o.expr->kind == ExprKind::kColumn && o.expr->qualifier.empty()) {
      size_t idx = 0;
      for (auto& it : st.items) {
        if (it.star) {
          idx += t.cols.size();
          continue;
        }
        if (!it.alias.empty() && iequals(it.alias, o.expr->name)) {
          key = items[idx];
          resolved = true;
          break;
        }
        ++idx;
      }
    }
    if (!resolved) {
      key.type = bind(*o.expr, t, alias);
      key.expr = o.expr.get();
    }
    if (key.type == VT::kVec || key.type == VT::kBool)
      fail(ErrorKind::kUnsupported, "cannot order by '" + o.expr->text + "'");
    keys.push_back({key, o.desc});
  }

  auto evalItem = [&](const Item& it, const RowView& r) {
    return it.expr != nullptr ? eval(*it.expr, r) : columnVal(r, it.col);
  };
  auto emitRow = [&](uint64_t off) {
    const RowView r = rowAt(t, off);
    std::vector<OutValue> row;
    row.reserve(items.size());
    for (const Item& it : items) row.push_back(toOut(evalItem(it, r)));
    res.rows.push_back(std::move(row));
  };

  const uint64_t need =
      st.hasLimit ? (st.limit > UINT64_MAX - st.offset ? UINT64_MAX : st.limit + st.offset) : UINT64_MAX;

  // Use the bounded heap when the primary key is the only secondary key.
  const bool primaryKeyTie = keys.size() == 2 &&
      (keys[1].item.col == t.pk || (keys[1].item.expr && keys[1].item.expr->kind == ExprKind::kColumn &&
                                   keys[1].item.expr->col == t.pk));
  if ((keys.size() == 1 || primaryKeyTie) && !keys[0].desc && st.hasLimit && keys[0].item.expr != nullptr &&
      keys[0].item.expr->kind == ExprKind::kL2) {
    const Expr* l2 = keys[0].item.expr;
    const Expr* colArg = nullptr;
    const Expr* litArg = nullptr;
    if (l2->lhs->kind == ExprKind::kColumn && l2->rhs->asVec) {
      colArg = l2->lhs.get();
      litArg = l2->rhs.get();
    } else if (l2->rhs->kind == ExprKind::kColumn && l2->lhs->asVec) {
      colArg = l2->rhs.get();
      litArg = l2->lhs.get();
    }
    if (colArg != nullptr) {
      struct Cand {
        double distance;
        int64_t pk;
        uint64_t off;
      };
      const bool descendingPk = primaryKeyTie && keys[1].desc;
      auto better = [descendingPk](const Cand& a, const Cand& b) {
        return a.distance < b.distance ||
               (a.distance == b.distance && (descendingPk ? a.pk > b.pk : a.pk < b.pk));
      };
      const std::vector<double> query(litArg->vec.begin(), litArg->vec.end());
      const double* q = query.data();
      const uint32_t dim = t.cols[colArg->col].param;
      const uint32_t voff = t.fixedOff[colArg->col];
      auto exactDistance = preparedDistance;
#if defined(__x86_64__) && (defined(__GNUC__) || defined(__clang__))
      if (dim >= 64 && __builtin_cpu_supports("avx512f")) exactDistance = preparedDistanceWide;
#endif
      std::vector<Cand> heap;
      if (need > 0) {
        heap.reserve(static_cast<size_t>(std::min<uint64_t>(need, 4096)) + 1);
        const double inf = std::numeric_limits<double>::infinity();
        double cutoff = inf;
        auto vectorAt = [&](uint64_t off) {
          return reinterpret_cast<const float*>(log_.payload(off) + voff);
        };
        auto consider = [&](int64_t pk, uint64_t off, const float* vector) {
          const double d2 = exactDistance(vector, q, dim);
          if (d2 > cutoff) return;
          const Cand candidate{std::sqrt(d2), pk, off};
          if (heap.size() == need && !better(candidate, heap.front())) return;
          heap.push_back(candidate);
          std::push_heap(heap.begin(), heap.end(), better);
          if (heap.size() > need) {
            std::pop_heap(heap.begin(), heap.end(), better);
            heap.pop_back();
          }
          if (heap.size() == need) {
            // Distinct squared distances can round to the same SQL distance.
            // Reject only beyond the square of the next representable distance.
            const double above = std::nextafter(heap.front().distance, inf);
            cutoff = above * above;
          }
        };
#if defined(__x86_64__) && (defined(__GNUC__) || defined(__clang__))
        const bool canFloatScreen = canScreenDistance(dim);
        const bool usedCodes = canFloatScreen &&
            scanVectorCodes(t, colArg->col, litArg->vec, st.where.get(), need, cutoff, consider);
        if (!usedCodes && canFloatScreen) {
          const float* probe = litArg->vec.data();
          const float floatInf = std::numeric_limits<float>::infinity();
          float bound = floatInf;
          const bool useWide = dim % 16 == 0 && __builtin_cpu_supports("avx512f") &&
                               __builtin_cpu_supports("fma");
          const auto screenDistance = useWide ? screenSquaredDistanceWide : screenSquaredDistance;
          auto screen = [&](int64_t pk, uint64_t off) {
            const float* vector = vectorAt(off);
            if (bound < floatInf) {
              const float approx = screenDistance(vector, probe, dim);
              if (approx > bound && std::isfinite(approx)) return;
            }
            const double previous = cutoff;
            consider(pk, off, vector);
            if (cutoff != previous) bound = screenCutoff(cutoff, dim);
          };
          if (st.where) {
            forEachMatching(t, st.where.get(), screen);
          } else {
            forEachVisible(t, [&](int64_t pk, uint64_t off) {
              screen(pk, off);
              return true;
            });
          }
        } else if (!usedCodes)
#endif
        {
          forEachMatching(t, st.where.get(), [&](int64_t pk, uint64_t off) {
            consider(pk, off, vectorAt(off));
          });
        }
      }
      std::sort(heap.begin(), heap.end(), better);
      const size_t begin = static_cast<size_t>(std::min<uint64_t>(st.offset, heap.size()));
      for (size_t i = begin; i < heap.size(); ++i) emitRow(heap[i].off);
      return res;
    }
  }

  std::vector<std::pair<int64_t, uint64_t>> cands;
  collectMatches(t, st.where.get(), cands);

  std::vector<uint32_t> order(cands.size());
  std::iota(order.begin(), order.end(), 0u);
  const size_t want = static_cast<size_t>(std::min<uint64_t>(need, order.size()));
  if (keys.empty()) {
    // Deterministic primary key order (also decides LIMIT without ORDER BY).
    auto byPk = [&](uint32_t a, uint32_t b) { return cands[a].first < cands[b].first; };
    if (want < order.size()) {
      std::partial_sort(order.begin(), order.begin() + static_cast<std::ptrdiff_t>(want), order.end(), byPk);
      order.resize(want);
    } else {
      std::sort(order.begin(), order.end(), byPk);
    }
  } else {
    const size_t nk = keys.size();
    std::vector<EvalVal> kv(cands.size() * nk);
    for (size_t i = 0; i < cands.size(); ++i) {
      const RowView r = rowAt(t, cands[i].second);
      for (size_t k = 0; k < nk; ++k) kv[i * nk + k] = evalItem(keys[k].item, r);
    }
    // Ties on every ORDER BY key are broken by ascending primary key.
    auto less = [&](uint32_t a, uint32_t b) {
      for (size_t k = 0; k < nk; ++k) {
        const int c = compareVals(kv[a * nk + k], kv[b * nk + k]);
        if (c != 0) return keys[k].desc ? c > 0 : c < 0;
      }
      return cands[a].first < cands[b].first;
    };
    if (want < order.size()) {
      std::partial_sort(order.begin(), order.begin() + static_cast<std::ptrdiff_t>(want), order.end(), less);
      order.resize(want);
    } else {
      std::sort(order.begin(), order.end(), less);
    }
  }

  const size_t begin = static_cast<size_t>(std::min<uint64_t>(st.offset, order.size()));
  res.rows.reserve(order.size() - begin);
  for (size_t i = begin; i < order.size(); ++i) emitRow(cands[order[i]].second);
  return res;
}

// ---------------------------------------------------------------------------
// Transactions

Result Database::begin() {
  if (inTxn_) fail(ErrorKind::kUnsupported, "nested transactions are not supported");
  log_.flush();
  txnStart_ = log_.end();
  overlay_.clear();
  txnIndexes_.clear();
  inTxn_ = true;
  return {};
}

Result Database::commit() {
  if (!inTxn_) return {};
  std::vector<Change> changes;
  for (auto& [id, rows] : overlay_) {
    Table* t = tables_.at(id).get();
    for (const auto& kv : rows) changes.push_back({t, kv.first, kv.second});
  }
  if (log_.end() > txnStart_) {
    const uint64_t start = log_.end();
    try {
      appendCommit();
      log_.sync();
    } catch (...) {
      log_.truncate(start);
      throw;
    }
  }
  applyCommitted(changes);
  overlay_.clear();
  txnIndexes_.clear();
  inTxn_ = false;
  return {};
}

Result Database::rollback() {
  if (!inTxn_) return {};
  log_.truncate(txnStart_);
  overlay_.clear();
  for (const auto& entry : txnIndexes_) {
    auto it = tables_.find(entry.first);
    if (it == tables_.end()) continue;
    const std::string& name = entry.second;
    auto& idx = it->second->indexes;
    idx.erase(std::remove_if(idx.begin(), idx.end(), [&](const VectorIndexDef& d) { return d.name == name; }),
              idx.end());
  }
  txnIndexes_.clear();
  inTxn_ = false;
  return {};
}

// ---------------------------------------------------------------------------
// Compaction: rewrite live data into a fresh log once most of it is garbage.

void Database::maybeCompact() {
  if (inTxn_) return;
  const uint64_t size = log_.end();
  if (deadBytes_ < compactMinDead_ || deadBytes_ * 2 < size) return;
  try {
    compact();
  } catch (const std::exception& e) {
    std::fprintf(stderr, "mvdb: compaction failed: %s\n", e.what());
  }
}

void Database::compact() {
  const std::string tmp = log_.path() + ".compact";
  std::vector<std::vector<uint64_t>> newOffsets;
  {
    LogWriter w(tmp);
    std::string payload;
    const uint8_t commitRec[8] = {kRecCommit, 0, 0, 0, 0, 0, 0, 0};
    for (const auto& kv : tables_) {
      const Table& t = *kv.second;
      payload = encodeCreateTable(t);
      w.append(payload.data(), static_cast<uint32_t>(payload.size()));
      for (const auto& d : t.indexes) {
        payload = encodeCreateIndex(t, d);
        w.append(payload.data(), static_cast<uint32_t>(payload.size()));
      }
      std::vector<uint64_t> offs;
      offs.reserve(t.rows.size());
      for (const auto& row : t.rows) offs.push_back(w.append(log_.payload(row.second), log_.payloadLen(row.second)));
      newOffsets.push_back(std::move(offs));
    }
    w.append(commitRec, sizeof(commitRec));
    w.finish();
  }
  log_.replaceWith(tmp);
  size_t ti = 0;
  for (auto& kv : tables_) {
    size_t i = 0;
    for (auto& row : kv.second->rows) row.second = newOffsets[ti][i++];
    kv.second->invalidateRowCaches();
    ++ti;
  }
  deadBytes_ = kCommitRecordSize;
}

}  // namespace mvdb
