# MiniVectorDB：JSON Lines 运行与重启复现

记录日期：2026-12-08；提交账号：`djwl235`。本文记录赛后对公开归档的运行验证，基线为 [`1cd447b`](https://github.com/yumingjs/oceanbase-2026-competition/commit/1cd447b354d3075239b387bd53ed797c12bbf4d9)。

## 构建

在仓库根目录执行。需要 C++17 编译器、CMake 3.16+；协议回归需要 Python 3。本次验证环境为 macOS arm64、AppleClang 21.0.0、CMake 4.2.0；Linux/WSL 与 Docker 的现有入口见 [MiniVectorDB 文档](../playoff/minivectordb.md#构建与运行)。

```bash
cmake -S . -B build -DCMAKE_BUILD_TYPE=Release -DMVDB_TESTS=ON
cmake --build build --parallel 2
./build/mvdb_unit_tests
```

## 一次运行：过滤 Top-K、回滚与错误后继续

下面的 `data` 指向新目录；保留这个变量，下一节会复用它。每条请求是一整行 JSON，不是直接向标准输入发送 SQL。

```bash
data="$(mktemp -d)"
./build/minivectordb --data-dir "$data" <<'JSONL'
{"id":"create","op":"execute","sql":"CREATE TABLE docs (id BIGINT PRIMARY KEY, category VARCHAR(16), embedding VECTOR(2));"}
{"id":"insert","op":"execute","sql":"INSERT INTO docs VALUES (1,'db','[3,4]'),(2,'db','[0,0]'),(3,'web','[0,0]'),(9007199254740993,'db','[6,8]');"}
{"id":"begin","op":"execute","sql":"BEGIN;"}
{"id":"update","op":"execute","sql":"UPDATE docs SET embedding='[0,0]' WHERE id=1;"}
{"id":"rollback","op":"execute","sql":"ROLLBACK;"}
{"id":"topk","op":"execute","search_mode":"exact","sql":"SELECT id,L2_DISTANCE(embedding,'[0,0]') AS distance FROM docs WHERE category='db' ORDER BY distance,id LIMIT 2;"}
{"id":"duplicate","op":"execute","sql":"INSERT INTO docs VALUES (4,'db','[1,1]'),(2,'db','[1,1]');"}
{"id":"after-error","op":"execute","sql":"SELECT id FROM docs WHERE id=4;"}
{"id":"stop","op":"shutdown"}
JSONL
```

关键输出：

```jsonl
{"type":"ready"}
{"id":"topk","ok":true,"columns":["id","distance"],"rows":[[2,0.0],[1,5.0]]}
{"id":"after-error","ok":true,"columns":["id"],"rows":[]}
{"id":"stop","ok":true}
```

这里只摘录部分响应；实际每条请求都有独立响应行。`duplicate` 的 `ok` 为 `false`，错误码为 `duplicate_key`。失败批次中先出现的主键 4 也没有写入，下一条查询正常执行。

`web` 行虽然距离为 0，仍先被 WHERE 排除。主键 1 的距离为 5，说明事务中的更新已回滚。字符串请求 ID 在响应中保持原类型。日志写在 stderr，stdout 用于 JSON Lines 报文。

## 复用同一目录重启

在同一个 shell 中继续执行，使用上一步的 `$data`，不要重新创建临时目录。

```bash
./build/minivectordb --data-dir "$data" <<'JSONL'
{"id":"reopen","op":"execute","sql":"SELECT id,embedding FROM docs ORDER BY id;"}
{"id":"stop-again","op":"shutdown"}
JSONL
```

重启后先重新输出 ready，再返回：

```jsonl
{"id":"reopen","ok":true,"columns":["id","embedding"],"rows":[[1,[3,4]],[2,[0,0]],[3,[0,0]],[9007199254740993,[6,8]]]}
```

向量以 JSON 数组返回；BIGINT `9007199254740993` 在报文中保持精确整数，使用 JavaScript 等客户端时应避免先转成有精度限制的浮点数再核对。已提交的四行保留，主键 4 仍不存在，主键 1 的向量仍为 `[3,4]`。

## 验证范围

除上述两段运行示例外，执行以下已有回归：

```bash
python3 tests/test_protocol.py --bin build/minivectordb
python3 tests/test_vector_parser.py build/minivectordb
```

本次 CMake 构建、单元测试、运行示例、重启读回及以上两项回归均通过。未在本次复现中运行 Docker 构建或正式平台评测；本记录不新增性能分数或赛时贡献结论。

实现入口：[协议与输出](../src/main.cpp)、[SQL 解析](../src/sql.cpp)、[事务与查询](../src/db.cpp)、[持久化日志](../src/storage.cpp)。
