#include <iomanip>
#include <iostream>
#include <random>
#include <sstream>
#include <string>

// Deterministic, synthetic training input; it contains no evaluation answers.
int main() {
  std::mt19937 rng(93017);
  std::normal_distribution<double> normal(0, 1);
  std::uniform_real_distribution<double> uniform(-1, 1);
  unsigned id = 0;
  auto request = [&](const std::string& sql) {
    std::cout << "{\"id\":" << ++id << ",\"op\":\"execute\",\"sql\":\"" << sql
              << "\",\"search_mode\":\"exact\"}\n";
  };
  for (int distribution = 0; distribution < 3; ++distribution) {
    const std::string table = "train" + std::to_string(distribution);
    auto vector = [&] {
      std::ostringstream out;
      out << std::setprecision(6) << '[';
      for (int d = 0; d < 128; ++d) {
        if (d) out << ',';
        double value = distribution == 1 ? uniform(rng) : normal(rng);
        if (distribution == 2 && rng() % 50 == 0) value *= 32;
        out << value;
      }
      out << ']';
      return out.str();
    };
    request("CREATE TABLE " + table + " (id BIGINT PRIMARY KEY, category VARCHAR(16), embedding VECTOR(128));");
    for (int first = 0; first < 10000; first += 100) {
      std::string sql = "INSERT INTO " + table + " VALUES ";
      for (int row = first; row < first + 100; ++row) {
        if (row != first) sql += ',';
        sql += '(' + std::to_string(row) + ",'cat" + std::to_string(rng() % 10) + "','" + vector() + "')";
      }
      request(sql + ';');
    }
    for (int query = 0; query < 320; ++query) {
      std::string sql = "SELECT id,L2_DISTANCE(embedding,'" + vector() + "') AS distance FROM " + table;
      if (query % 2) sql += " WHERE category='cat" + std::to_string(rng() % 10) + "'";
      sql += " ORDER BY distance";
      if (query % 3) sql += ",id";
      request(sql + " LIMIT 10;");
    }
    request("DROP TABLE " + table + ';');
  }
  std::cout << "{\"id\":" << ++id << ",\"op\":\"shutdown\"}\n";
}
