// JSON Lines front end for the competition's stdin/stdout protocol.
#include <unistd.h>

#include <cerrno>
#include <charconv>
#include <chrono>
#include <cmath>
#include <csignal>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <string>
#include <string_view>
#include <unordered_map>

#include "common.h"
#include "db.h"
#include "sql.h"

namespace mvdb {
namespace {

class InvalidRequest : public std::runtime_error {
 public:
  using std::runtime_error::runtime_error;
};

// Validate the whole JSON object and keep each field's source span. In
// particular, echoing the validated id span preserves any JSON number exactly.
class JsonReader {
 public:
  using Object = std::unordered_map<std::string, std::string_view>;

  explicit JsonReader(std::string_view input) : input_(input) {}

  Object readRequest() {
    skipSpace();
    auto fields = readObject(0);
    skipSpace();
    if (pos_ != input_.size()) invalidJson();
    return fields;
  }

  std::string readString(bool decode = true) {
    expect('"');
    std::string out;
    for (;;) {
      const size_t ascii = pos_;
      skipOrdinaryStringBytes();
      if (decode) out.append(input_.substr(ascii, pos_ - ascii));
      const size_t start = pos_;
      const unsigned char c = get();
      if (c == '"') return out;
      if (c < 0x20) invalidJson();
      if (c == '\\') {
        const uint32_t code = readEscape();
        if (decode) appendCodePoint(out, code);
      } else {
        if (c >= 0x80) readUtf8(c);
        if (decode) out.append(input_.substr(start, pos_ - start));
      }
    }
  }

 private:
  [[noreturn]] static void invalidJson() { throw InvalidRequest("invalid JSON request object"); }

  char peek() const { return pos_ < input_.size() ? input_[pos_] : '\0'; }
  char get() {
    if (pos_ == input_.size()) invalidJson();
    return input_[pos_++];
  }
  bool take(char c) {
    if (peek() != c) return false;
    ++pos_;
    return true;
  }
  void expect(char c) {
    if (!take(c)) invalidJson();
  }
  void skipSpace() {
    while (peek() == ' ' || peek() == '\t' || peek() == '\r') ++pos_;
  }

  void skipOrdinaryStringBytes() {
    constexpr uint64_t ones = 0x0101010101010101;
    constexpr uint64_t high = 0x8080808080808080;
    auto hasZero = [](uint64_t word) { return ((word - ones) & ~word & high) != 0; };
    while (input_.size() - pos_ >= sizeof(uint64_t)) {
      uint64_t word;
      std::memcpy(&word, input_.data() + pos_, sizeof(word));
      // For ASCII bytes, adding 0x60 sets the high bit precisely when the
      // byte is at least 0x20. Non-ASCII bytes go to the UTF-8 validator.
      if ((word & high) != 0 || ((word + 0x60 * ones) & high) != high ||
          hasZero(word ^ ('"' * ones)) || hasZero(word ^ ('\\' * ones))) break;
      pos_ += sizeof(word);
    }
    while (pos_ < input_.size()) {
      const unsigned char c = input_[pos_];
      if (c < 0x20 || c >= 0x80 || c == '"' || c == '\\') break;
      ++pos_;
    }
  }

  Object readObject(unsigned depth) {
    expect('{');
    skipSpace();
    Object fields;
    if (take('}')) return fields;
    do {
      skipSpace();
      auto key = readString();
      skipSpace();
      expect(':');
      skipSpace();
      const size_t start = pos_;
      readValue(depth + 1);
      if (!fields.emplace(std::move(key), input_.substr(start, pos_ - start)).second)
        throw InvalidRequest("duplicate JSON object key");
      skipSpace();
    } while (take(','));
    expect('}');
    return fields;
  }

  void readValue(unsigned depth) {
    if (depth > 128) throw InvalidRequest("JSON nesting limit exceeded");
    switch (peek()) {
      case '{': readObject(depth); return;
      case '[':
        ++pos_;
        skipSpace();
        if (take(']')) return;
        do {
          skipSpace();
          readValue(depth + 1);
          skipSpace();
        } while (take(','));
        expect(']');
        return;
      case '"': readString(false); return;
      case 't': readLiteral("true"); return;
      case 'f': readLiteral("false"); return;
      case 'n': readLiteral("null"); return;
      default: readNumber(); return;
    }
  }

  void readLiteral(std::string_view value) {
    if (input_.substr(pos_, value.size()) != value) invalidJson();
    pos_ += value.size();
  }

  void readDigits() {
    if (peek() < '0' || peek() > '9') invalidJson();
    do {
      ++pos_;
    } while (peek() >= '0' && peek() <= '9');
  }

  void readNumber() {
    take('-');
    if (!take('0')) readDigits();
    if (take('.')) readDigits();
    if (take('e') || take('E')) {
      if (!take('+')) take('-');
      readDigits();
    }
  }

  uint32_t readHex4() {
    uint32_t value = 0;
    for (int i = 0; i < 4; ++i) {
      const char c = get();
      value *= 16;
      if (c >= '0' && c <= '9') value += c - '0';
      else if (c >= 'a' && c <= 'f') value += c - 'a' + 10;
      else if (c >= 'A' && c <= 'F') value += c - 'A' + 10;
      else invalidJson();
    }
    return value;
  }

  uint32_t readEscape() {
    const char c = get();
    switch (c) {
      case '"': case '\\': case '/': return c;
      case 'b': return '\b';
      case 'f': return '\f';
      case 'n': return '\n';
      case 'r': return '\r';
      case 't': return '\t';
      case 'u': {
        const uint32_t high = readHex4();
        if (high < 0xD800 || high > 0xDFFF) return high;
        if (high > 0xDBFF) invalidJson();
        expect('\\');
        expect('u');
        const uint32_t low = readHex4();
        if (low < 0xDC00 || low > 0xDFFF) invalidJson();
        return 0x10000 + ((high - 0xD800) << 10) + (low - 0xDC00);
      }
      default: invalidJson();
    }
  }

  void readUtf8(unsigned char first) {
    if (first < 0xC2 || first > 0xF4) invalidJson();
    const unsigned extra = first < 0xE0 ? 1 : first < 0xF0 ? 2 : 3;
    uint32_t code = first & (0x7F >> (extra + 1));
    for (unsigned i = 0; i < extra; ++i) {
      const unsigned char c = get();
      if ((c & 0xC0) != 0x80) invalidJson();
      code = (code << 6) | (c & 0x3F);
    }
    const uint32_t minimum[] = {0, 0x80, 0x800, 0x10000};
    if (code < minimum[extra] || (code >= 0xD800 && code <= 0xDFFF) || code > 0x10FFFF)
      invalidJson();
  }

  static void appendCodePoint(std::string& out, uint32_t code) {
    if (code < 0x80) {
      out += static_cast<char>(code);
      return;
    }
    const unsigned extra = code < 0x800 ? 1 : code < 0x10000 ? 2 : 3;
    const unsigned char lead[] = {0, 0xC0, 0xE0, 0xF0};
    out += static_cast<char>(lead[extra] | (code >> (6 * extra)));
    for (unsigned i = extra; i > 0; --i)
      out += static_cast<char>(0x80 | ((code >> (6 * (i - 1))) & 0x3F));
  }

  std::string_view input_;
  size_t pos_ = 0;
};

std::string_view stringField(const JsonReader::Object& fields, const char* key, std::string& decoded) {
  const auto it = fields.find(key);
  if (it == fields.end() || it->second.front() != '"')
    throw InvalidRequest(std::string(key) + " must be a string");
  // readRequest already validated the string, including its UTF-8 bytes.
  const auto quoted = it->second;
  if (quoted.find('\\') == std::string_view::npos)
    return quoted.substr(1, quoted.size() - 2);
  decoded = JsonReader(quoted).readString();
  return decoded;
}

void appendJsonString(std::string& out, std::string_view s) {
  out += '"';
  for (unsigned char c : s) {
    switch (c) {
      case '"': out += "\\\""; break;
      case '\\': out += "\\\\"; break;
      case '\n': out += "\\n"; break;
      case '\r': out += "\\r"; break;
      case '\t': out += "\\t"; break;
      case '\b': out += "\\b"; break;
      case '\f': out += "\\f"; break;
      default:
        if (c < 0x20) {
          char buf[8];
          std::snprintf(buf, sizeof(buf), "\\u%04x", static_cast<unsigned>(c));
          out += buf;
        } else {
          out += static_cast<char>(c);
        }
    }
  }
  out += '"';
}

void appendDouble(std::string& out, double d) {
  if (!std::isfinite(d)) fail(ErrorKind::kInternal, "non-finite query result");
  char buf[64];
  const auto r = std::to_chars(buf, buf + sizeof(buf), d);
  const std::string_view s(buf, static_cast<size_t>(r.ptr - buf));
  out += s;
  if (s.find_first_of(".eE") == std::string_view::npos) out += ".0";
}

void appendResult(std::string& out, const Result& r) {
  out += ",\"ok\":true";
  switch (r.kind) {
    case Result::kOk: break;
    case Result::kAffected:
      out += ",\"affected_rows\":";
      out += std::to_string(r.affected);
      break;
    case Result::kRows: {
      out += ",\"columns\":[";
      for (size_t i = 0; i < r.columns.size(); ++i) {
        if (i) out += ',';
        appendJsonString(out, r.columns[i]);
      }
      out += "],\"rows\":[";
      for (size_t i = 0; i < r.rows.size(); ++i) {
        if (i) out += ',';
        out += '[';
        const auto& row = r.rows[i];
        for (size_t j = 0; j < row.size(); ++j) {
          if (j) out += ',';
          const OutValue& v = row[j];
          switch (v.kind) {
            case OutValue::kInt: out += std::to_string(v.i); break;
            case OutValue::kDouble: appendDouble(out, v.d); break;
            case OutValue::kString: appendJsonString(out, v.s); break;
            case OutValue::kVector: out += v.s; break;
          }
        }
        out += ']';
      }
      out += ']';
      break;
    }
  }
}

void appendError(std::string& out, size_t prefix, const char* code, std::string_view message) {
  out.resize(prefix);
  out += ",\"ok\":false,\"error\":{\"code\":";
  appendJsonString(out, code);
  out += ",\"message\":";
  appendJsonString(out, message);
  out += '}';
}

void writeOut(std::string_view s) {
  while (!s.empty()) {
    const ssize_t w = ::write(STDOUT_FILENO, s.data(), s.size());
    if (w < 0 && errno == EINTR) continue;
    if (w <= 0) std::_Exit(1);
    s.remove_prefix(static_cast<size_t>(w));
  }
}

void onTerminate(int) {
  // Acknowledged commits are durable. Recovery discards any open transaction.
  std::_Exit(0);
}

class RequestReader {
 public:
  bool next(std::string& line) {
    line.clear();
    for (;;) {
      if (begin_ == end_) {
        ssize_t count;
        do {
          count = ::read(STDIN_FILENO, buffer_, sizeof(buffer_));
        } while (count < 0 && errno == EINTR);
        if (count <= 0) {
          failed_ = count < 0;
          return false;  // Only newline-terminated requests are executed.
        }
        begin_ = buffer_;
        end_ = buffer_ + count;
      }

      const auto* newline = static_cast<const char*>(std::memchr(begin_, '\n', end_ - begin_));
      const char* limit = newline != nullptr ? newline : end_;
      line.append(begin_, limit - begin_);
      begin_ = limit;
      if (newline != nullptr) {
        ++begin_;
        return true;
      }
    }
  }

  bool failed() const { return failed_; }

 private:
  char buffer_[64 * 1024];
  const char* begin_ = buffer_;
  const char* end_ = buffer_;
  bool failed_ = false;
};

int serve(Database& db) {
  writeOut("{\"type\":\"ready\"}\n");

  RequestReader requests;
  std::string line;
  std::string out;
  while (requests.next(line)) {
    out = "{\"id\":null";
    size_t prefix = out.size();
    bool shutdown = false;
    int status = 0;
    try {
      const auto fields = JsonReader(line).readRequest();
      const auto id = fields.find("id");
      if (id == fields.end()) throw InvalidRequest("missing id");
      out = "{\"id\":";
      // An ID can contain JSON whitespace outside strings. Keep stdout line-framed.
      for (char c : id->second) {
        if (c != '\r') out += c;
      }
      prefix = out.size();

      std::string decodedOp;
      const auto op = stringField(fields, "op", decodedOp);
      if (op == "execute") {
        std::string decodedSql;
        std::string decodedMode;
        const auto sql = stringField(fields, "sql", decodedSql);
        const auto mode = fields.count("search_mode") ? stringField(fields, "search_mode", decodedMode) : "exact";
        if (mode != "exact" && mode != "ann")
          throw InvalidRequest("search_mode must be exact or ann");
        db.setAnnMode(mode == "ann");
        auto stmt = parseStatement(sql);
        appendResult(out, db.execute(*stmt));
      } else if (op == "shutdown") {
        shutdown = true;
        db.close();
        out += ",\"ok\":true";
      } else {
        throw InvalidRequest("unknown operation");
      }
    } catch (const InvalidRequest& e) {
      appendError(out, prefix, "invalid_request", e.what());
    } catch (const DbError& e) {
      appendError(out, prefix, errorName(e.kind()), e.what());
      status = 1;
    } catch (const std::exception& e) {
      appendError(out, prefix, errorName(ErrorKind::kInternal), e.what());
      status = 1;
    }
    out += "}\n";
    writeOut(out);
    if (shutdown) return status;
  }

  db.close();
  return requests.failed() ? 1 : 0;
}

}  // namespace
}  // namespace mvdb

int main(int argc, char** argv) {
  using namespace mvdb;
  std::string dataDir = "/data";
  if (const char* env = std::getenv("MVDB_DATA_DIR")) dataDir = env;
  for (int i = 1; i < argc; ++i) {
    if (std::string_view(argv[i]) == "--data-dir" && i + 1 < argc) {
      dataDir = argv[++i];
    } else {
      std::fprintf(stderr, "usage: %s [--data-dir DIR]\n", argv[0]);
      return 2;
    }
  }
  std::signal(SIGPIPE, SIG_IGN);
  std::signal(SIGTERM, onTerminate);
  std::signal(SIGINT, onTerminate);

  const auto t0 = std::chrono::steady_clock::now();
  Database db(dataDir);
  try {
    db.open();
    const auto ms = std::chrono::duration_cast<std::chrono::milliseconds>(
        std::chrono::steady_clock::now() - t0).count();
    std::fprintf(stderr, "mvdb: ready, data dir %s, %zu tables, %llu rows, recovery %lld ms\n",
                 dataDir.c_str(), db.tableCount(), static_cast<unsigned long long>(db.rowCount()),
                 static_cast<long long>(ms));
    return serve(db);
  } catch (const std::exception& e) {
    std::fprintf(stderr, "mvdb: %s: %s\n", dataDir.c_str(), e.what());
    return 1;
  }
}
