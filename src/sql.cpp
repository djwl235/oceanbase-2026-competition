#include "sql.h"

#include <algorithm>
#include <cctype>
#include <cerrno>
#include <cmath>
#include <cstdlib>
#include <cstring>

#include "common.h"

namespace mvdb {
namespace {

enum class Tok : uint8_t { kIdent, kQuoted, kInt, kNumber, kString, kSymbol, kEnd };

struct Token {
  Tok type;
  std::string text;
  size_t begin;
  size_t end;
};

bool isIdentStart(unsigned char c) { return std::isalpha(c) || c == '_' || c >= 0x80; }
bool isIdentChar(unsigned char c) { return std::isalnum(c) || c == '_' || c == '$' || c >= 0x80; }
bool isDigit(char c) { return c >= '0' && c <= '9'; }

std::vector<Token> tokenize(std::string_view s) {
  std::vector<Token> out;
  size_t i = 0;
  const size_t n = s.size();
  while (i < n) {
    const unsigned char c = s[i];
    if (std::isspace(c)) {
      ++i;
      continue;
    }
    if (c == '-' && i + 1 < n && s[i + 1] == '-') {
      while (i < n && s[i] != '\n') ++i;
      continue;
    }
    if (c == '#') {
      while (i < n && s[i] != '\n') ++i;
      continue;
    }
    if (c == '/' && i + 1 < n && s[i + 1] == '*') {
      size_t e = s.find("*/", i + 2);
      if (e == std::string_view::npos) fail(ErrorKind::kIncomplete, "unterminated comment");
      i = e + 2;
      continue;
    }
    const size_t b = i;
    if (isIdentStart(c)) {
      while (i < n && isIdentChar(s[i])) ++i;
      out.push_back({Tok::kIdent, std::string(s.substr(b, i - b)), b, i});
      continue;
    }
    if (isDigit(c) || (c == '.' && i + 1 < n && isDigit(s[i + 1]))) {
      bool isInt = true;
      while (i < n && isDigit(s[i])) ++i;
      if (i < n && s[i] == '.') {
        isInt = false;
        ++i;
        while (i < n && isDigit(s[i])) ++i;
      }
      if (i < n && (s[i] == 'e' || s[i] == 'E')) {
        size_t save = i++;
        if (i < n && (s[i] == '+' || s[i] == '-')) ++i;
        if (i < n && isDigit(s[i])) {
          isInt = false;
          while (i < n && isDigit(s[i])) ++i;
        } else {
          i = save;
        }
      }
      if (i < n && isIdentChar(s[i])) fail(ErrorKind::kSyntax, "malformed number near position " + std::to_string(b));
      out.push_back({isInt ? Tok::kInt : Tok::kNumber, std::string(s.substr(b, i - b)), b, i});
      continue;
    }
    if (c == '\'' || c == '"') {
      std::string v;
      ++i;
      bool closed = false;
      const char* quote = nullptr;
      while (i < n) {
        const char* start = s.data() + i;
        if (quote == nullptr || start > quote) {
          quote = static_cast<const char*>(std::memchr(start, c, n - i));
          if (quote == nullptr) break;
        }
        const size_t span = static_cast<size_t>(quote - start);
        const auto* slash = static_cast<const char*>(std::memchr(start, '\\', span));
        const size_t ordinary = slash == nullptr ? span : static_cast<size_t>(slash - start);
        v.append(start, ordinary);
        i += ordinary;
        if (slash != nullptr) {
          const char e = s[i + 1];
          switch (e) {
            case 'n': v += '\n'; break;
            case 't': v += '\t'; break;
            case 'r': v += '\r'; break;
            case 'b': v += '\b'; break;
            case '0': v += '\0'; break;
            case 'Z': v += '\x1a'; break;
            default: v += e; break;
          }
          i += 2;
          continue;
        }
        if (i + 1 < n && s[i + 1] == static_cast<char>(c)) {
          v += static_cast<char>(c);
          i += 2;
          continue;
        }
        ++i;
        closed = true;
        break;
      }
      if (!closed) fail(ErrorKind::kIncomplete, "unterminated string literal");
      out.push_back({Tok::kString, std::move(v), b, i});
      continue;
    }
    if (c == '`') {
      std::string v;
      ++i;
      bool closed = false;
      while (i < n) {
        if (s[i] == '`') {
          if (i + 1 < n && s[i + 1] == '`') {
            v += '`';
            i += 2;
            continue;
          }
          ++i;
          closed = true;
          break;
        }
        v += s[i++];
      }
      if (!closed) fail(ErrorKind::kIncomplete, "unterminated quoted identifier");
      out.push_back({Tok::kQuoted, std::move(v), b, i});
      continue;
    }
    if (i + 1 < n) {
      std::string_view two = s.substr(i, 2);
      if (two == "<=" || two == ">=" || two == "<>" || two == "!=" || two == "==" || two == "||" ||
          two == "&&") {
        out.push_back({Tok::kSymbol, std::string(two), b, i + 2});
        i += 2;
        continue;
      }
    }
    if (c != 0 && std::strchr("(),;*=<>.-+[]/%!@:", c) != nullptr) {
      out.push_back({Tok::kSymbol, std::string(1, static_cast<char>(c)), b, i + 1});
      ++i;
      continue;
    }
    fail(ErrorKind::kSyntax, "unexpected character at position " + std::to_string(b));
  }
  out.push_back({Tok::kEnd, "", n, n});
  return out;
}

// Words that signal a recognised SQL feature outside the supported subset.
const char* const kUnsupportedWords[] = {
    "JOIN",     "INNER",     "LEFT",       "RIGHT",   "FULL",     "OUTER",    "CROSS",
    "NATURAL",  "GROUP",     "HAVING",     "UNION",   "INTERSECT", "EXCEPT",  "OR",
    "NOT",      "IN",        "LIKE",       "IS",      "NULL",     "BETWEEN",  "DISTINCT",
    "EXISTS",   "CASE",      "XOR",        "REGEXP",  "RLIKE",    "FOR",      "INTO",
    "WITH",     "OVER",      "WINDOW",     "USING",   "ON",       "ALL",      "ANY",
    "SOME",     "DEFAULT",   "AUTO_INCREMENT", "UNIQUE", "FOREIGN", "REFERENCES", "CHECK",
    "CONSTRAINT", "KEY",     "INDEX",      "ORDER",   "LIMIT",    "SAVEPOINT", "TO",
    "RELEASE",  "COLLATE",   "TRUE",       "FALSE",   "DIV",      "MOD",      "ESCAPE",
};

const char* const kNotAlias[] = {
    "FROM",  "WHERE", "ORDER", "LIMIT", "GROUP",   "HAVING", "JOIN",  "INNER", "LEFT", "RIGHT",
    "FULL",  "CROSS", "NATURAL", "UNION", "FOR",   "ON",     "USING", "WINDOW", "OFFSET", "SET",
    "INTO",  "VALUES", "AND",  "OR",    "STRAIGHT_JOIN",
};

class Parser {
 public:
  explicit Parser(std::string_view src) : src_(src), toks_(tokenize(src)) {}

  std::unique_ptr<Statement> parse() {
    auto st = std::make_unique<Statement>();
    const Token& t = cur();
    if (t.type == Tok::kEnd) fail(ErrorKind::kSyntax, "empty statement");
    if (t.type != Tok::kIdent) unexpected();
    if (acceptWord("CREATE")) {
      if (acceptWord("TABLE")) {
        parseCreateTable(*st);
      } else if (acceptWord("VECTOR")) {
        expectWord("INDEX");
        parseCreateIndex(*st);
      } else {
        fail(ErrorKind::kUnsupported, "unsupported CREATE statement");
      }
    } else if (acceptWord("DROP")) {
      if (!acceptWord("TABLE")) fail(ErrorKind::kUnsupported, "unsupported DROP statement");
      parseDrop(*st);
    } else if (acceptWord("INSERT")) {
      parseInsert(*st);
    } else if (acceptWord("SELECT")) {
      parseSelect(*st);
    } else if (acceptWord("UPDATE")) {
      parseUpdate(*st);
    } else if (acceptWord("DELETE")) {
      parseDelete(*st);
    } else if (acceptWord("BEGIN")) {
      acceptWord("WORK");
      st->kind = StmtKind::kBegin;
    } else if (acceptWord("START")) {
      expectWord("TRANSACTION");
      st->kind = StmtKind::kBegin;
    } else if (acceptWord("COMMIT")) {
      acceptWord("WORK");
      st->kind = StmtKind::kCommit;
    } else if (acceptWord("ROLLBACK")) {
      acceptWord("WORK");
      st->kind = StmtKind::kRollback;
    } else if (acceptWord("SET")) {
      parseSet(*st);
    } else {
      fail(ErrorKind::kUnsupported, "unsupported statement: " + t.text);
    }
    while (acceptSym(";")) {
    }
    if (cur().type != Tok::kEnd) unexpected();
    return st;
  }

 private:
  const Token& cur() const { return toks_[pos_]; }
  const Token& at(size_t k) const { return toks_[std::min(pos_ + k, toks_.size() - 1)]; }
  const Token& prev() const { return toks_[pos_ - 1]; }

  static bool wordIs(const Token& t, const char* kw) { return t.type == Tok::kIdent && iequals(t.text, kw); }
  bool isWord(const char* kw, size_t k = 0) const { return wordIs(at(k), kw); }
  bool acceptWord(const char* kw) {
    if (!isWord(kw)) return false;
    ++pos_;
    return true;
  }
  void expectWord(const char* kw) {
    if (!acceptWord(kw)) unexpected();
  }
  bool isSym(const char* s, size_t k = 0) const { return at(k).type == Tok::kSymbol && at(k).text == s; }
  bool acceptSym(const char* s) {
    if (!isSym(s)) return false;
    ++pos_;
    return true;
  }
  void expectSym(const char* s) {
    if (!acceptSym(s)) unexpected();
  }

  std::string expectIdent() {
    const Token& t = cur();
    if (t.type == Tok::kIdent || t.type == Tok::kQuoted) {
      ++pos_;
      return t.text;
    }
    unexpected();
  }

  uint64_t expectUnsigned() {
    const Token& t = cur();
    if (t.type != Tok::kInt) unexpected();
    ++pos_;
    uint64_t v = 0;
    for (char ch : t.text) {
      uint64_t d = static_cast<uint64_t>(ch - '0');
      if (v > (UINT64_MAX - d) / 10) fail(ErrorKind::kOutOfRange, "number too large: " + t.text);
      v = v * 10 + d;
    }
    return v;
  }

  static bool inList(const Token& t, const char* const* list, size_t n) {
    if (t.type != Tok::kIdent) return false;
    for (size_t i = 0; i < n; ++i)
      if (iequals(t.text, list[i])) return true;
    return false;
  }

  [[noreturn]] void unexpected() const {
    const Token& t = cur();
    if (inList(t, kUnsupportedWords, std::size(kUnsupportedWords)))
      fail(ErrorKind::kUnsupported, "unsupported SQL feature: " + t.text);
    if (t.type == Tok::kSymbol &&
        (t.text == "+" || t.text == "-" || t.text == "*" || t.text == "/" || t.text == "%" || t.text == "||" ||
         t.text == "&&" || t.text == "!"))
      fail(ErrorKind::kUnsupported, "unsupported operator: " + t.text);
    if (t.type == Tok::kEnd) fail(ErrorKind::kIncomplete, "unexpected end of statement");
    fail(ErrorKind::kSyntax, "unexpected token '" + std::string(src_.substr(t.begin, t.end - t.begin)) +
                                 "' at position " + std::to_string(t.begin));
  }

  void skipBalancedParens() {
    expectSym("(");
    int depth = 1;
    while (depth > 0) {
      if (cur().type == Tok::kEnd) unexpected();
      if (isSym("(")) ++depth;
      if (isSym(")")) --depth;
      ++pos_;
    }
  }

  void skipIndexOptions() {
    for (;;) {
      if (acceptWord("WITH")) {
        skipBalancedParens();
      } else if (acceptWord("USING")) {
        expectIdent();
      } else {
        break;
      }
    }
  }

  void parseSet(Statement& st) {
    st.kind = StmtKind::kSet;
    if (!acceptWord("SESSION") && !acceptWord("GLOBAL")) acceptWord("LOCAL");
    while (acceptSym("@")) {
    }
    std::string name = expectIdent();
    while (acceptSym(".")) name = expectIdent();
    if (acceptSym(":")) {
      expectSym("=");
    } else if (!acceptSym("=") && !acceptWord("TO")) {
      unexpected();
    }
    const Token& v = cur();
    if (v.type != Tok::kIdent && v.type != Tok::kQuoted && v.type != Tok::kString && v.type != Tok::kInt) unexpected();
    st.setName = std::move(name);
    st.setValue = v.text;
    ++pos_;
  }

  void parseCreateTable(Statement& st) {
    st.kind = StmtKind::kCreateTable;
    if (acceptWord("IF")) {
      expectWord("NOT");
      expectWord("EXISTS");
      st.ifNotExists = true;
    }
    st.table = expectIdent();
    expectSym("(");
    bool pkSeen = false;
    for (;;) {
      if (acceptWord("PRIMARY")) {
        expectWord("KEY");
        expectSym("(");
        std::string name = expectIdent();
        if (isSym(",")) fail(ErrorKind::kUnsupported, "composite primary keys are not supported");
        expectSym(")");
        if (pkSeen) fail(ErrorKind::kInvalidSchema, "multiple primary keys defined");
        pkSeen = true;
        st.pkName = name;
      } else if (isWord("VECTOR") && isWord("INDEX", 1)) {
        pos_ += 2;
        InlineIndex idx;
        idx.name = expectIdent();
        expectSym("(");
        idx.column = expectIdent();
        expectSym(")");
        skipIndexOptions();
        st.inlineIndexes.push_back(std::move(idx));
      } else if (isWord("UNIQUE") || isWord("KEY") || isWord("INDEX") || isWord("CONSTRAINT") ||
                 isWord("FOREIGN") || isWord("CHECK") || isWord("FULLTEXT")) {
        fail(ErrorKind::kUnsupported, "table constraint not supported: " + cur().text);
      } else {
        ColumnDef cd;
        cd.name = expectIdent();
        const Token& ty = cur();
        if (wordIs(ty, "BIGINT")) {
          ++pos_;
          if (acceptSym("(")) {
            expectUnsigned();
            expectSym(")");
          }
          cd.type = ColType::kBigInt;
        } else if (wordIs(ty, "VARCHAR")) {
          ++pos_;
          expectSym("(");
          uint64_t n = expectUnsigned();
          expectSym(")");
          if (n > 1000000) fail(ErrorKind::kInvalidSchema, "VARCHAR length too large");
          cd.type = ColType::kVarchar;
          cd.param = static_cast<uint32_t>(n);
        } else if (wordIs(ty, "VECTOR")) {
          ++pos_;
          expectSym("(");
          uint64_t n = expectUnsigned();
          expectSym(")");
          if (n == 0 || n > 65535) fail(ErrorKind::kInvalidSchema, "invalid VECTOR dimension");
          cd.type = ColType::kVector;
          cd.param = static_cast<uint32_t>(n);
        } else if (ty.type == Tok::kIdent) {
          fail(ErrorKind::kUnsupported, "unsupported column type: " + ty.text);
        } else {
          unexpected();
        }
        for (;;) {
          if (acceptWord("PRIMARY")) {
            expectWord("KEY");
            if (pkSeen) fail(ErrorKind::kInvalidSchema, "multiple primary keys defined");
            pkSeen = true;
            st.pkName = cd.name;
          } else if (isWord("NOT") && isWord("NULL", 1)) {
            pos_ += 2;
          } else {
            break;
          }
        }
        st.columns.push_back(std::move(cd));
      }
      if (acceptSym(",")) continue;
      expectSym(")");
      break;
    }
    if (!pkSeen) fail(ErrorKind::kInvalidSchema, "table must declare a BIGINT primary key");
  }

  void parseCreateIndex(Statement& st) {
    st.kind = StmtKind::kCreateIndex;
    st.indexName = expectIdent();
    expectWord("ON");
    st.table = expectIdent();
    expectSym("(");
    st.indexColumn = expectIdent();
    if (isSym(",")) fail(ErrorKind::kUnsupported, "multi-column vector index is not supported");
    expectSym(")");
    skipIndexOptions();
  }

  void parseDrop(Statement& st) {
    st.kind = StmtKind::kDropTable;
    if (acceptWord("IF")) {
      expectWord("EXISTS");
      st.ifExists = true;
    }
    st.table = expectIdent();
    if (isSym(",")) fail(ErrorKind::kUnsupported, "dropping multiple tables is not supported");
  }

  void parseInsert(Statement& st) {
    st.kind = StmtKind::kInsert;
    acceptWord("INTO");
    st.table = expectIdent();
    if (acceptSym("(")) {
      if (isSym(")")) unexpected();
      do {
        st.insertColumns.push_back(expectIdent());
      } while (acceptSym(","));
      expectSym(")");
    }
    if (isWord("SELECT")) fail(ErrorKind::kUnsupported, "INSERT ... SELECT is not supported");
    if (!acceptWord("VALUES") && !acceptWord("VALUE")) unexpected();
    do {
      expectSym("(");
      std::vector<std::unique_ptr<Expr>> row;
      if (!isSym(")")) {
        do {
          row.push_back(parseOperand(false));
        } while (acceptSym(","));
      }
      expectSym(")");
      st.insertRows.push_back(std::move(row));
    } while (acceptSym(","));
  }

  void parseTableRef(Statement& st) {
    st.table = expectIdent();
    if (isSym(".")) fail(ErrorKind::kUnsupported, "qualified table names are not supported");
    if (acceptWord("AS")) {
      st.tableAlias = expectIdent();
    } else if ((cur().type == Tok::kIdent && !inList(cur(), kNotAlias, std::size(kNotAlias))) ||
               cur().type == Tok::kQuoted) {
      st.tableAlias = expectIdent();
    }
    if (isSym(",")) fail(ErrorKind::kUnsupported, "multi-table queries are not supported");
  }

  void parseSelect(Statement& st) {
    st.kind = StmtKind::kSelect;
    if (isWord("DISTINCT")) unexpected();
    acceptWord("ALL");
    do {
      SelectItem item;
      if (acceptSym("*")) {
        item.star = true;
      } else {
        const size_t b = cur().begin;
        item.expr = parseOperand();
        item.label = std::string(src_.substr(b, prev().end - b));
        if (acceptWord("AS")) {
          if (cur().type == Tok::kString) {
            item.alias = cur().text;
            ++pos_;
          } else {
            item.alias = expectIdent();
          }
        } else if ((cur().type == Tok::kIdent && !inList(cur(), kNotAlias, std::size(kNotAlias))) ||
                   cur().type == Tok::kQuoted) {
          item.alias = expectIdent();
        }
      }
      st.items.push_back(std::move(item));
    } while (acceptSym(","));
    if (!acceptWord("FROM")) {
      if (cur().type == Tok::kEnd) fail(ErrorKind::kUnsupported, "SELECT without FROM is not supported");
      unexpected();
    }
    parseTableRef(st);
    if (acceptWord("WHERE")) st.where = parseCondition();
    if (acceptWord("ORDER")) {
      expectWord("BY");
      do {
        OrderItem o;
        o.expr = parseOperand();
        if (acceptWord("DESC")) {
          o.desc = true;
        } else {
          acceptWord("ASC");
        }
        st.orderBy.push_back(std::move(o));
      } while (acceptSym(","));
    }
    if (acceptWord("LIMIT")) {
      uint64_t a = expectUnsigned();
      if (acceptSym(",")) {
        st.offset = a;
        st.limit = expectUnsigned();
      } else {
        st.limit = a;
        if (acceptWord("OFFSET")) st.offset = expectUnsigned();
      }
      st.hasLimit = true;
    }
  }

  void parseUpdate(Statement& st) {
    st.kind = StmtKind::kUpdate;
    st.table = expectIdent();
    if (isSym(",")) fail(ErrorKind::kUnsupported, "multi-table UPDATE is not supported");
    expectWord("SET");
    do {
      std::string col = expectIdent();
      if (acceptSym(".")) col = expectIdent();
      expectSym("=");
      st.sets.emplace_back(std::move(col), parseOperand());
    } while (acceptSym(","));
    if (acceptWord("WHERE")) st.where = parseCondition();
  }

  void parseDelete(Statement& st) {
    st.kind = StmtKind::kDelete;
    expectWord("FROM");
    st.table = expectIdent();
    if (isSym(",")) fail(ErrorKind::kUnsupported, "multi-table DELETE is not supported");
    if (acceptWord("WHERE")) st.where = parseCondition();
  }

  std::unique_ptr<Expr> parseCondition() {
    auto e = parseAnd();
    if (isWord("OR") || isWord("XOR") || isSym("||")) unexpected();
    return e;
  }

  std::unique_ptr<Expr> parseAnd() {
    const size_t b = cur().begin;
    auto l = parseCompare();
    while (acceptWord("AND") || acceptSym("&&")) {
      auto r = parseCompare();
      auto e = std::make_unique<Expr>();
      e->kind = ExprKind::kAnd;
      e->lhs = std::move(l);
      e->rhs = std::move(r);
      e->text = std::string(src_.substr(b, prev().end - b));
      l = std::move(e);
    }
    return l;
  }

  std::unique_ptr<Expr> parseCompare() {
    const size_t b = cur().begin;
    auto l = parseOperand();
    CmpOp op;
    if (acceptSym("=") || acceptSym("==")) {
      op = CmpOp::kEq;
    } else if (acceptSym("!=") || acceptSym("<>")) {
      op = CmpOp::kNe;
    } else if (acceptSym("<")) {
      op = CmpOp::kLt;
    } else if (acceptSym("<=")) {
      op = CmpOp::kLe;
    } else if (acceptSym(">")) {
      op = CmpOp::kGt;
    } else if (acceptSym(">=")) {
      op = CmpOp::kGe;
    } else {
      if (isWord("NOT") || isWord("IN") || isWord("LIKE") || isWord("IS") || isWord("BETWEEN") ||
          isWord("REGEXP") || isWord("RLIKE"))
        unexpected();
      return l;
    }
    auto r = parseOperand();
    auto e = std::make_unique<Expr>();
    e->kind = ExprKind::kCompare;
    e->op = op;
    e->lhs = std::move(l);
    e->rhs = std::move(r);
    e->text = std::string(src_.substr(b, prev().end - b));
    return e;
  }

  std::unique_ptr<Expr> parseOperand(bool keepText = true) {
    auto e = parsePrimary(keepText);
    if (isSym("+") || isSym("-") || isSym("*") || isSym("/") || isSym("%") || isWord("DIV") || isWord("MOD"))
      unexpected();
    return e;
  }

  static int64_t parseIntLiteral(const std::string& text, bool negative) {
    uint64_t v = 0;
    for (char ch : text) {
      uint64_t d = static_cast<uint64_t>(ch - '0');
      if (v > (UINT64_MAX - d) / 10) fail(ErrorKind::kOutOfRange, "integer literal out of range: " + text);
      v = v * 10 + d;
    }
    const uint64_t limit = negative ? (uint64_t{1} << 63) : (uint64_t{1} << 63) - 1;
    if (v > limit) fail(ErrorKind::kOutOfRange, "integer literal out of BIGINT range: " + text);
    if (negative) return v == (uint64_t{1} << 63) ? INT64_MIN : -static_cast<int64_t>(v);
    return static_cast<int64_t>(v);
  }

  static double parseDoubleLiteral(const std::string& text) {
    errno = 0;
    double d = std::strtod(text.c_str(), nullptr);
    if (!std::isfinite(d)) fail(ErrorKind::kOutOfRange, "numeric literal out of range: " + text);
    return d;
  }

  std::unique_ptr<Expr> parsePrimary(bool keepText) {
    Token& t = toks_[pos_];
    const size_t b = t.begin;
    if (isSym("(")) {
      if (isWord("SELECT", 1)) fail(ErrorKind::kUnsupported, "subqueries are not supported");
      ++pos_;
      auto inner = parseCondition();
      expectSym(")");
      return inner;
    }
    auto e = std::make_unique<Expr>();
    if (isSym("-") || isSym("+")) {
      const bool neg = isSym("-");
      ++pos_;
      const Token& n = cur();
      if (n.type == Tok::kInt) {
        e->kind = ExprKind::kInt;
        e->ival = parseIntLiteral(n.text, neg);
      } else if (n.type == Tok::kNumber) {
        e->kind = ExprKind::kDouble;
        e->dval = parseDoubleLiteral(n.text);
        if (neg) e->dval = -e->dval;
      } else {
        fail(ErrorKind::kUnsupported, "arithmetic expressions are not supported");
      }
      ++pos_;
    } else if (t.type == Tok::kInt) {
      e->kind = ExprKind::kInt;
      e->ival = parseIntLiteral(t.text, false);
      ++pos_;
    } else if (t.type == Tok::kNumber) {
      e->kind = ExprKind::kDouble;
      e->dval = parseDoubleLiteral(t.text);
      ++pos_;
    } else if (t.type == Tok::kString) {
      e->kind = ExprKind::kString;
      e->sval = std::move(t.text);
      ++pos_;
    } else if (isSym("[")) {
      ++pos_;
      while (!isSym("]")) {
        if (cur().type == Tok::kEnd) fail(ErrorKind::kSyntax, "unterminated vector literal");
        ++pos_;
      }
      const size_t end = cur().end;
      ++pos_;
      e->kind = ExprKind::kVectorLit;
      e->sval = std::string(src_.substr(b, end - b));
    } else if (t.type == Tok::kIdent || t.type == Tok::kQuoted) {
      if (t.type == Tok::kIdent && (wordIs(t, "NULL") || wordIs(t, "TRUE") || wordIs(t, "FALSE")))
        fail(ErrorKind::kUnsupported, "unsupported literal: " + t.text);
      if (t.type == Tok::kIdent && isSym("(", 1)) {
        if (!iequals(t.text, "L2_DISTANCE"))
          fail(ErrorKind::kUnsupported, "unsupported function: " + t.text);
        pos_ += 2;
        e->kind = ExprKind::kL2;
        e->lhs = parseOperand();
        expectSym(",");
        e->rhs = parseOperand();
        if (isSym(",")) fail(ErrorKind::kSyntax, "L2_DISTANCE takes exactly two arguments");
        expectSym(")");
      } else {
        e->kind = ExprKind::kColumn;
        e->name = t.text;
        ++pos_;
        if (acceptSym(".")) {
          e->qualifier = e->name;
          if (isSym("*")) fail(ErrorKind::kUnsupported, "qualified * is not supported");
          e->name = expectIdent();
        }
      }
    } else {
      unexpected();
    }
    if (keepText) e->text = std::string(src_.substr(b, prev().end - b));
    return e;
  }

  std::string_view src_;
  std::vector<Token> toks_;
  size_t pos_ = 0;
};

}  // namespace

std::unique_ptr<Statement> parseStatement(std::string_view sql) { return Parser(sql).parse(); }

}  // namespace mvdb
