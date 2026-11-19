// Append-only, checksummed log file read through mmap.
//
// File layout: 16-byte header ("MVDBLOG1" + reserved), then records:
//   [u32 payload_len][u32 crc32c(payload)][payload][zero padding to 8 bytes]
// Every record starts at an 8-byte aligned offset, so float data inside a
// payload can be read in place.
#pragma once

#include <cstdint>
#include <functional>
#include <string>
#include <vector>

namespace mvdb {

class LogFile {
 public:
  static constexpr uint64_t kHeaderSize = 16;

  LogFile() = default;
  LogFile(const LogFile&) = delete;
  LogFile& operator=(const LogFile&) = delete;
  ~LogFile();

  // Opens (creating if needed) <dir>/mvdb.log.
  void open(const std::string& dir);
  void close();

  // Calls fn(offset, payload, len) for every intact record from the start of
  // the file and returns the offset just past the last intact record.
  uint64_t scan(const std::function<void(uint64_t, const uint8_t*, uint32_t)>& fn) const;

  // Appends a record (buffered) and returns its offset.
  uint64_t append(const void* payload, uint32_t len);
  // Writes buffered records to the file (no fsync).
  void flush();
  // flush() + fdatasync().
  void sync();
  // Discards everything at or after `end` (buffered or written).
  void truncate(uint64_t end);

  uint64_t end() const { return fileEnd_ + pending_.size(); }
  bool hasPending() const { return !pending_.empty(); }
  const uint8_t* payload(uint64_t off) const { return map_ + off + 8; }
  uint32_t payloadLen(uint64_t off) const;
  static uint64_t recordSize(uint32_t len) { return 8 + ((static_cast<uint64_t>(len) + 7) & ~uint64_t{7}); }
  uint64_t recordSizeAt(uint64_t off) const { return recordSize(payloadLen(off)); }

  const std::string& path() const { return path_; }
  const std::string& dir() const { return dir_; }

  // Atomically replaces the log with a fully written and synced file.
  void replaceWith(const std::string& newPath);

 private:
  void mapFile();
  void ensureMapped();

  std::string dir_;
  std::string path_;
  int fd_ = -1;
  uint8_t* map_ = nullptr;
  uint64_t mapLen_ = 0;
  uint64_t fileEnd_ = 0;
  std::vector<uint8_t> pending_;
};

// Sequential writer for building a brand-new log file (used by compaction).
class LogWriter {
 public:
  explicit LogWriter(const std::string& path);
  ~LogWriter();
  uint64_t append(const void* payload, uint32_t len);
  void finish();  // flush + fsync + close

 private:
  void flushBuffer();
  std::string path_;
  int fd_ = -1;
  uint64_t written_ = 0;
  std::vector<uint8_t> buf_;
};

void writeAll(int fd, const void* data, size_t len, uint64_t offset);
void syncDir(const std::string& dir);
int dataSync(int fd);

}  // namespace mvdb
