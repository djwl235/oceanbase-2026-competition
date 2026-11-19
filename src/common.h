// Shared error type and small utilities.
#pragma once

#include <cstddef>
#include <cstdint>
#include <stdexcept>
#include <string>
#include <string_view>

namespace mvdb {

// Semantic error kinds. The protocol layer maps them to the names/codes the
// test driver expects (see errorName).
enum class ErrorKind {
  kSyntax,
  kIncomplete,  // statement ended early; reported as a syntax error
  kUnsupported,
  kTableExists,
  kTableNotFound,
  kColumnNotFound,
  kDuplicateColumn,
  kDuplicateKey,
  kDimensionMismatch,
  kInvalidVector,
  kTypeMismatch,
  kValueTooLong,
  kOutOfRange,
  kColumnCountMismatch,
  kInvalidSchema,
  kIndexExists,
  kTransaction,
  kIo,
  kInternal,
};

const char* errorName(ErrorKind kind);

class DbError : public std::runtime_error {
 public:
  DbError(ErrorKind kind, const std::string& msg) : std::runtime_error(msg), kind_(kind) {}
  ErrorKind kind() const { return kind_; }

 private:
  ErrorKind kind_;
};

[[noreturn]] void fail(ErrorKind kind, const std::string& msg);

uint32_t crc32c(const void* data, size_t len);
// Table-driven implementation, used to cross-check the hardware path.
uint32_t crc32cPortable(const void* data, size_t len);

// Number of Unicode code points in a UTF-8 string.
size_t utf8Length(std::string_view s);

bool iequals(std::string_view a, std::string_view b);

}  // namespace mvdb
