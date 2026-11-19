#include "common.h"

#include <array>
#include <cstring>

#if defined(__aarch64__) && defined(__ARM_FEATURE_CRC32)
#include <arm_acle.h>
#endif

namespace mvdb {

const char* errorName(ErrorKind kind) {
  switch (kind) {
    case ErrorKind::kSyntax:
    case ErrorKind::kIncomplete: return "syntax_error";
    case ErrorKind::kUnsupported: return "unsupported_sql";
    case ErrorKind::kTableExists: return "table_exists";
    case ErrorKind::kTableNotFound: return "table_not_found";
    case ErrorKind::kColumnNotFound: return "column_not_found";
    case ErrorKind::kDuplicateColumn: return "duplicate_column";
    case ErrorKind::kDuplicateKey: return "duplicate_key";
    case ErrorKind::kDimensionMismatch: return "dimension_mismatch";
    case ErrorKind::kInvalidVector: return "invalid_vector";
    case ErrorKind::kTypeMismatch: return "type_mismatch";
    case ErrorKind::kValueTooLong: return "value_too_long";
    case ErrorKind::kOutOfRange: return "out_of_range";
    case ErrorKind::kColumnCountMismatch: return "column_count_mismatch";
    case ErrorKind::kInvalidSchema: return "invalid_schema";
    case ErrorKind::kIndexExists: return "index_exists";
    case ErrorKind::kTransaction: return "transaction_error";
    case ErrorKind::kIo: return "io_error";
    case ErrorKind::kInternal: return "internal_error";
  }
  return "internal_error";
}

void fail(ErrorKind kind, const std::string& msg) { throw DbError(kind, msg); }

namespace {

std::array<uint32_t, 256> makeCrcTable() {
  std::array<uint32_t, 256> table{};
  for (uint32_t i = 0; i < 256; ++i) {
    uint32_t c = i;
    for (int k = 0; k < 8; ++k) c = (c & 1) ? (c >> 1) ^ 0x82F63B78u : (c >> 1);
    table[i] = c;
  }
  return table;
}

const std::array<uint32_t, 256> kCrcTable = makeCrcTable();

uint32_t crc32cSoft(const uint8_t* p, size_t len, uint32_t c) {
  for (size_t i = 0; i < len; ++i) c = kCrcTable[(c ^ p[i]) & 0xFF] ^ (c >> 8);
  return c;
}

#if defined(__x86_64__) && (defined(__GNUC__) || defined(__clang__))
__attribute__((target("sse4.2"))) uint32_t crc32cHw(const uint8_t* p, size_t len, uint32_t c) {
  uint64_t c64 = c;
  for (; len >= 8; p += 8, len -= 8) {
    uint64_t v;
    std::memcpy(&v, p, 8);
    c64 = __builtin_ia32_crc32di(c64, v);
  }
  c = static_cast<uint32_t>(c64);
  for (; len > 0; ++p, --len) c = __builtin_ia32_crc32qi(c, *p);
  return c;
}
const bool kHwCrc = __builtin_cpu_supports("sse4.2");
#elif defined(__aarch64__) && defined(__ARM_FEATURE_CRC32)
uint32_t crc32cHw(const uint8_t* p, size_t len, uint32_t c) {
  for (; len >= 8; p += 8, len -= 8) {
    uint64_t v;
    std::memcpy(&v, p, 8);
    c = __crc32cd(c, v);
  }
  for (; len > 0; ++p, --len) c = __crc32cb(c, *p);
  return c;
}
const bool kHwCrc = true;
#else
uint32_t crc32cHw(const uint8_t* p, size_t len, uint32_t c) { return crc32cSoft(p, len, c); }
const bool kHwCrc = false;
#endif

}  // namespace

uint32_t crc32c(const void* data, size_t len) {
  const auto* p = static_cast<const uint8_t*>(data);
  const uint32_t c = kHwCrc ? crc32cHw(p, len, 0xFFFFFFFFu) : crc32cSoft(p, len, 0xFFFFFFFFu);
  return c ^ 0xFFFFFFFFu;
}

uint32_t crc32cPortable(const void* data, size_t len) {
  return crc32cSoft(static_cast<const uint8_t*>(data), len, 0xFFFFFFFFu) ^ 0xFFFFFFFFu;
}

size_t utf8Length(std::string_view s) {
  size_t n = 0;
  for (unsigned char c : s) n += (c & 0xC0) != 0x80;
  return n;
}

bool iequals(std::string_view a, std::string_view b) {
  if (a.size() != b.size()) return false;
  for (size_t i = 0; i < a.size(); ++i) {
    unsigned char x = a[i], y = b[i];
    if (x >= 'A' && x <= 'Z') x += 32;
    if (y >= 'A' && y <= 'Z') y += 32;
    if (x != y) return false;
  }
  return true;
}

}  // namespace mvdb
