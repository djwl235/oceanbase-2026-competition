// Unit checks for pieces that are hard to observe through SQL.
#include <cmath>
#include <cstdio>
#include <cstring>
#include <random>
#include <string>
#include <vector>

#include "../src/common.h"
#include "../src/db.h"

using namespace mvdb;

static int failures = 0;

#define CHECK(cond)                                                    \
  do {                                                                 \
    if (!(cond)) {                                                     \
      std::fprintf(stderr, "%s:%d: CHECK failed: %s\n", __FILE__, __LINE__, #cond); \
      ++failures;                                                      \
    }                                                                  \
  } while (0)

static bool vectorRejected(const char* lit) {
  std::vector<float> v;
  try {
    parseVectorLiteral(lit, v);
    return false;
  } catch (const DbError& e) {
    return e.kind() == ErrorKind::kInvalidVector;
  }
}

static std::vector<float> vec(const char* lit) {
  std::vector<float> v;
  parseVectorLiteral(lit, v);
  return v;
}

int main() {
  // Hardware CRC32C must agree with the table implementation at every length
  // and alignment; known answer for "123456789" is 0xE3069283.
  CHECK(crc32c("123456789", 9) == 0xE3069283u);
  CHECK(crc32cPortable("123456789", 9) == 0xE3069283u);
  std::mt19937_64 rng(42);
  std::vector<unsigned char> buf(4096);
  for (auto& b : buf) b = static_cast<unsigned char>(rng());
  for (size_t off = 0; off < 16; ++off)
    for (size_t len = 0; len < 600; len += 7)
      CHECK(crc32c(buf.data() + off, len) == crc32cPortable(buf.data() + off, len));

  // Vector literals.
  CHECK(vec("[1,2,3]").size() == 3);
  CHECK(vec(" [ 1 , -2.5e1 ,+3 ] ")[1] == -25.0f);
  CHECK(vec("[]").empty());
  CHECK(vec("[16777217]")[0] == 16777216.0f);              // rounds to float32
  CHECK(vec("[3.4028235e38]")[0] == 3.4028234663852886e38f);  // rounds down to FLT_MAX
  CHECK(vec("[1e-50]")[0] == 0.0f);                          // underflow is finite
  CHECK(vectorRejected("[NaN]"));
  CHECK(vectorRejected("[nan]"));
  CHECK(vectorRejected("[Infinity]"));
  CHECK(vectorRejected("[-inf]"));
  CHECK(vectorRejected("[1e39]"));
  CHECK(vectorRejected("[3.4028236e38]"));  // rounds to infinity
  CHECK(vectorRejected("[1e400]"));
  CHECK(vectorRejected("[1,]"));
  CHECK(vectorRejected("[,1]"));
  CHECK(vectorRejected("[1 2]"));
  CHECK(vectorRejected("1,2"));
  CHECK(vectorRejected("[1,2]x"));
  CHECK(vectorRejected("[0x10]"));
  CHECK(vectorRejected("[1e]"));
  CHECK(vectorRejected("['1']"));

  // Distance kernel against a straightforward double-precision loop.
  std::uniform_real_distribution<float> dist(-10.0f, 10.0f);
  for (uint32_t dim : {1u, 2u, 7u, 8u, 9u, 128u, 129u, 768u}) {
    std::vector<float> a(dim), b(dim);
    for (uint32_t i = 0; i < dim; ++i) {
      a[i] = dist(rng);
      b[i] = dist(rng);
    }
    double s = 0;
    for (uint32_t i = 0; i < dim; ++i) {
      const double d = static_cast<double>(a[i]) - b[i];
      s += d * d;
    }
    CHECK(std::fabs(l2Squared(a.data(), b.data(), dim) - s) <= 1e-12 * s);
  }
  const float p[2] = {3, 4}, o[2] = {0, 0};
  CHECK(l2Distance(p, o, 2) == 5.0);

  if (failures == 0) std::printf("unit tests passed\n");
  return failures == 0 ? 0 : 1;
}
