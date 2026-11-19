// SQL subset: AST and parser.
#pragma once

#include <cstdint>
#include <memory>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

namespace mvdb {

enum class ColType : uint8_t { kBigInt = 1, kVarchar = 2, kVector = 3 };

struct ColumnDef {
  std::string name;
  ColType type = ColType::kBigInt;
  uint32_t param = 0;  // VARCHAR length or VECTOR dimension
};

enum class CmpOp : uint8_t { kEq, kNe, kLt, kLe, kGt, kGe };

enum class ExprKind : uint8_t {
  kColumn,
  kInt,
  kDouble,
  kString,
  kVectorLit,  // unquoted [1,2,3]
  kL2,         // L2_DISTANCE(lhs, rhs)
  kCompare,
  kAnd,
};

struct Expr {
  ExprKind kind = ExprKind::kInt;
  std::string text;  // source text, used as the default column label
  std::string qualifier;
  std::string name;
  int64_t ival = 0;
  double dval = 0;
  std::string sval;
  CmpOp op = CmpOp::kEq;
  std::unique_ptr<Expr> lhs, rhs;

  // Filled in by the executor when binding the expression to a table.
  int col = -1;
  bool asVec = false;      // string literal used as a vector
  std::vector<float> vec;  // parsed vector literal
};

enum class StmtKind : uint8_t {
  kCreateTable,
  kCreateIndex,
  kDropTable,
  kInsert,
  kSelect,
  kUpdate,
  kDelete,
  kBegin,
  kCommit,
  kRollback,
  kSet,
};

struct SelectItem {
  bool star = false;
  std::unique_ptr<Expr> expr;
  std::string label;
  std::string alias;
};

struct OrderItem {
  std::unique_ptr<Expr> expr;
  bool desc = false;
};

struct InlineIndex {
  std::string name;
  std::string column;
};

struct Statement {
  StmtKind kind = StmtKind::kSelect;
  std::string table;
  std::string tableAlias;

  // CREATE TABLE
  std::vector<ColumnDef> columns;
  std::string pkName;
  bool ifNotExists = false;
  std::vector<InlineIndex> inlineIndexes;

  // CREATE VECTOR INDEX
  std::string indexName;
  std::string indexColumn;

  // DROP TABLE
  bool ifExists = false;

  // INSERT
  std::vector<std::string> insertColumns;
  std::vector<std::vector<std::unique_ptr<Expr>>> insertRows;

  // SELECT / UPDATE / DELETE
  std::vector<SelectItem> items;
  std::unique_ptr<Expr> where;
  std::vector<OrderItem> orderBy;
  bool hasLimit = false;
  uint64_t limit = 0;
  uint64_t offset = 0;
  std::vector<std::pair<std::string, std::unique_ptr<Expr>>> sets;

  // SET name = value
  std::string setName;
  std::string setValue;
};

// Parses one statement (an optional trailing ';' is allowed). Throws DbError.
std::unique_ptr<Statement> parseStatement(std::string_view sql);

}  // namespace mvdb
