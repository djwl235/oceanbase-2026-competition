#include "storage.h"

#include <fcntl.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>

#include <algorithm>
#include <cerrno>
#include <cstring>

#include "common.h"

namespace mvdb {
namespace {

constexpr char kMagic[8] = {'M', 'V', 'D', 'B', 'L', 'O', 'G', '1'};
// Virtual address space reserved for the mapping; the file can grow into it
// without remapping. Only touched pages consume memory.
constexpr uint64_t kMapReserve = uint64_t{1} << 36;
constexpr size_t kFlushThreshold = 4u << 20;

[[noreturn]] void ioFail(const std::string& what) {
  fail(ErrorKind::kIo, what + ": " + std::strerror(errno));
}

void makeDirs(const std::string& dir) {
  std::string cur;
  for (size_t i = 0; i <= dir.size(); ++i) {
    if (i == dir.size() || dir[i] == '/') {
      if (!cur.empty() && ::mkdir(cur.c_str(), 0755) != 0 && errno != EEXIST) ioFail("mkdir " + cur);
    }
    if (i < dir.size()) cur += dir[i];
  }
}

void appendRecord(std::vector<uint8_t>& buf, const void* payload, uint32_t len) {
  const uint32_t crc = crc32c(payload, len);
  const size_t start = buf.size();
  buf.resize(start + LogFile::recordSize(len), 0);
  std::memcpy(buf.data() + start, &len, 4);
  std::memcpy(buf.data() + start + 4, &crc, 4);
  if (len > 0) std::memcpy(buf.data() + start + 8, payload, len);
}

}  // namespace

int dataSync(int fd) {
#if defined(__linux__)
  return ::fdatasync(fd);
#else
  return ::fsync(fd);
#endif
}

void writeAll(int fd, const void* data, size_t len, uint64_t offset) {
  const auto* p = static_cast<const uint8_t*>(data);
  while (len > 0) {
    ssize_t n = ::pwrite(fd, p, len, static_cast<off_t>(offset));
    if (n < 0) {
      if (errno == EINTR) continue;
      ioFail("write");
    }
    p += n;
    len -= static_cast<size_t>(n);
    offset += static_cast<uint64_t>(n);
  }
}

void syncDir(const std::string& dir) {
  int fd = ::open(dir.c_str(), O_RDONLY);
  if (fd >= 0) {
    ::fsync(fd);
    ::close(fd);
  }
}

LogFile::~LogFile() { close(); }

void LogFile::close() {
  if (map_ != nullptr) {
    ::munmap(map_, mapLen_);
    map_ = nullptr;
  }
  if (fd_ >= 0) {
    ::close(fd_);
    fd_ = -1;
  }
}

void LogFile::open(const std::string& dir) {
  dir_ = dir;
  path_ = dir + "/mvdb.log";
  makeDirs(dir);
  ::unlink((path_ + ".compact").c_str());
  fd_ = ::open(path_.c_str(), O_RDWR | O_CREAT | O_CLOEXEC, 0644);
  if (fd_ < 0) ioFail("open " + path_);
  struct stat stbuf {};
  if (::fstat(fd_, &stbuf) != 0) ioFail("stat " + path_);
  uint64_t size = static_cast<uint64_t>(stbuf.st_size);
  if (size < kHeaderSize) {
    uint8_t hdr[kHeaderSize] = {};
    std::memcpy(hdr, kMagic, sizeof(kMagic));
    if (::ftruncate(fd_, 0) != 0) ioFail("truncate " + path_);
    writeAll(fd_, hdr, sizeof(hdr), 0);
    if (dataSync(fd_) != 0) ioFail("sync " + path_);
    syncDir(dir);
    size = kHeaderSize;
  } else {
    char magic[sizeof(kMagic)];
    if (::pread(fd_, magic, sizeof(magic), 0) != static_cast<ssize_t>(sizeof(magic)) ||
        std::memcmp(magic, kMagic, sizeof(kMagic)) != 0)
      fail(ErrorKind::kIo, "not a MiniVectorDB log file: " + path_);
  }
  fileEnd_ = size;
  mapFile();
}

void LogFile::mapFile() {
  if (map_ != nullptr) {
    ::munmap(map_, mapLen_);
    map_ = nullptr;
  }
  // Reserve generously so the file can grow without remapping; fall back to
  // smaller reservations if address space is limited.
  const uint64_t minLen = (fileEnd_ * 2 + (1u << 20)) & ~uint64_t{(1u << 20) - 1};
  uint64_t len = std::max<uint64_t>(kMapReserve, minLen);
  for (;;) {
    void* p = ::mmap(nullptr, len, PROT_READ, MAP_SHARED, fd_, 0);
    if (p != MAP_FAILED) {
      map_ = static_cast<uint8_t*>(p);
      mapLen_ = len;
      return;
    }
    if (len <= minLen) ioFail("mmap " + path_);
    len = std::max<uint64_t>(len / 8, minLen);
  }
}

void LogFile::ensureMapped() {
  if (fileEnd_ > mapLen_) mapFile();
}

uint32_t LogFile::payloadLen(uint64_t off) const {
  uint32_t len;
  std::memcpy(&len, map_ + off, 4);
  return len;
}

uint64_t LogFile::scan(const std::function<void(uint64_t, const uint8_t*, uint32_t)>& fn) const {
  uint64_t off = kHeaderSize;
  while (off + 8 <= fileEnd_) {
    uint32_t len, crc;
    std::memcpy(&len, map_ + off, 4);
    std::memcpy(&crc, map_ + off + 4, 4);
    if (len == 0) break;
    const uint64_t size = recordSize(len);
    if (size > fileEnd_ - off) break;
    if (crc32c(map_ + off + 8, len) != crc) break;
    fn(off, map_ + off + 8, len);
    off += size;
  }
  return off;
}

uint64_t LogFile::append(const void* payload, uint32_t len) {
  const uint64_t off = end();
  appendRecord(pending_, payload, len);
  if (pending_.size() >= kFlushThreshold) flush();
  return off;
}

void LogFile::flush() {
  if (pending_.empty()) return;
  writeAll(fd_, pending_.data(), pending_.size(), fileEnd_);
  fileEnd_ += pending_.size();
  pending_.clear();
  ensureMapped();
}

void LogFile::sync() {
  flush();
  if (dataSync(fd_) != 0) ioFail("sync " + path_);
}

void LogFile::truncate(uint64_t newEnd) {
  if (newEnd >= fileEnd_) {
    pending_.resize(static_cast<size_t>(newEnd - fileEnd_));
    return;
  }
  pending_.clear();
  if (::ftruncate(fd_, static_cast<off_t>(newEnd)) != 0) ioFail("truncate " + path_);
  fileEnd_ = newEnd;
}

void LogFile::replaceWith(const std::string& newPath) {
  if (::rename(newPath.c_str(), path_.c_str()) != 0) ioFail("rename " + newPath);
  syncDir(dir_);
  close();
  fd_ = ::open(path_.c_str(), O_RDWR | O_CLOEXEC);
  if (fd_ < 0) ioFail("open " + path_);
  struct stat stbuf {};
  if (::fstat(fd_, &stbuf) != 0) ioFail("stat " + path_);
  fileEnd_ = static_cast<uint64_t>(stbuf.st_size);
  pending_.clear();
  mapFile();
}

LogWriter::LogWriter(const std::string& path) : path_(path) {
  fd_ = ::open(path.c_str(), O_RDWR | O_CREAT | O_TRUNC | O_CLOEXEC, 0644);
  if (fd_ < 0) ioFail("open " + path);
  uint8_t hdr[LogFile::kHeaderSize] = {};
  std::memcpy(hdr, kMagic, sizeof(kMagic));
  buf_.insert(buf_.end(), hdr, hdr + sizeof(hdr));
}

LogWriter::~LogWriter() {
  if (fd_ >= 0) ::close(fd_);
}

uint64_t LogWriter::append(const void* payload, uint32_t len) {
  const uint64_t off = written_ + buf_.size();
  appendRecord(buf_, payload, len);
  if (buf_.size() >= kFlushThreshold) flushBuffer();
  return off;
}

void LogWriter::flushBuffer() {
  writeAll(fd_, buf_.data(), buf_.size(), written_);
  written_ += buf_.size();
  buf_.clear();
}

void LogWriter::finish() {
  flushBuffer();
  if (dataSync(fd_) != 0) ioFail("sync " + path_);
  ::close(fd_);
  fd_ = -1;
}

}  // namespace mvdb
