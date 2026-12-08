# MiniVectorDB

MiniVectorDB 是「雏草姬万岁」队伍为 2026 OceanBase 数据库大赛加赛题一实现的单机向量数据库。它以 C++17 实现 SQL 子集、过滤向量检索、事务和崩溃恢复，通过标准输入和标准输出交换 JSON Lines。 [官方赛题入口](https://open.oceanbase.com/train/detail/21?questionId=600081)

## 构建与运行

以下命令从仓库根目录运行。

使用 Linux 或 WSL。原生构建需要 GCC、CMake 3.16+ 和 Python 3，Python 用于验证。

~~~bash
cmake -S . -B build -DCMAKE_BUILD_TYPE=Release -DMVDB_TESTS=ON
cmake --build build --parallel 2
~~~

下面从空目录写入三行数据，再执行带过滤条件的精确近邻查询。

~~~bash
data="$(mktemp -d)"
./build/minivectordb --data-dir "$data" <<'JSONL'
{"id":1,"op":"execute","sql":"CREATE TABLE docs (id BIGINT PRIMARY KEY, category VARCHAR(16), embedding VECTOR(2));"}
{"id":2,"op":"execute","sql":"INSERT INTO docs VALUES (1,'db','[3,4]'),(2,'db','[0,0]'),(3,'web','[0,0]');"}
{"id":3,"op":"execute","search_mode":"exact","sql":"SELECT id, L2_DISTANCE(embedding, '[0,0]') AS distance FROM docs WHERE category = 'db' ORDER BY distance, id LIMIT 1;"}
{"id":4,"op":"shutdown"}
JSONL
~~~

进程完成恢复后输出 `{"type":"ready"}`，查询 `id=3` 返回列 `["id","distance"]` 和行 `[[2,0]]`。重新启动时传入同一个 `--data-dir` 即可读取已提交的数据。 [官方 STDIO 协议](https://github.com/oceanbase/seekdb/blob/f4d4e26653af823a7601668802f80e374ad6643c/STDIO_PROTOCOL.md)

容器构建使用 Ubuntu 24.04 和 GCC。构建时运行仓库内的 `train.cpp` 生成固定随机种子的训练负载，为二进制应用基于运行剖面的编译优化（PGO）。

~~~bash
docker build -t minivectordb:local .
data="$(mktemp -d)"
docker run --rm -i --mount "type=bind,src=$data,dst=/data" minivectordb:local
~~~

运行握手、过滤 Top-K、失败批次、事务回滚和复用数据目录重启的完整示例，见 [djwl235 的运行复现记录](../competition-contributions/djwl235-minivectordb-run.md)。

## 验证

以下用例覆盖 SQL 与协议、向量解析、Top-K 正确性、进程崩溃恢复和随机操作交叉检查。压测使用合成数据，并用 Python 暴力搜索抽查精确检索结果。

~~~bash
./build/mvdb_unit_tests
python3 tests/test_protocol.py
python3 tests/test_vector_parser.py build/minivectordb
python3 tests/test_topk.py
python3 tests/crash_test.py --iterations 12 --seed 1
python3 tests/fuzz.py --steps 400 --seed 1
python3 tests/bench.py --rows 2000 --queries 100 --seed 1
~~~

官方公开样例可从固定版本取得，并用同一二进制运行。

~~~bash
fixtures="$(mktemp -d)"
git -C "$fixtures" init -q
git -C "$fixtures" fetch --depth=1 https://github.com/oceanbase/seekdb.git f4d4e26653af823a7601668802f80e374ad6643c
git -C "$fixtures" checkout --quiet --detach FETCH_HEAD
python3 tests/run_cases.py --cases "$fixtures/mysqltest"
~~~

## Prompt 专项实验

以下脚本使用五行合成数据，分别检查原始类型兼容性、标量距离排序与向量 Top-K。预期 `types-adapted` 和 `vector-topk` 的第二条记录为主键 75。本轮三次独立运行的输出摘要一致。

~~~bash
python3 tests/topk_position_probe.py build/minivectordb --runs 3
~~~

## 实现

- `src/main.cpp` 处理请求和响应，`src/sql.cpp` 解析 SQL。
- `src/db.cpp` 实现事务、过滤、排序和向量检索。精确检索按欧氏距离排序，支持等值过滤、按主键排序，并按 CPU 能力选择向量距离的 SIMD 实现。
- `src/storage.cpp` 管理追加日志、校验和与内存映射。提交记录界定恢复边界，成功响应前完成同步。

## 署名与版权

**雏草姬万岁** · 2026 OceanBase 数据库大赛

公开归档维护者 **Liangyu Kong** · **东北大学计算机科学与工程学院**

参赛记录和发布范围见 [COMPETITION.md](../COMPETITION.md)。权利归属及第三方参考见 [COPYRIGHT.md](../COPYRIGHT.md)。
