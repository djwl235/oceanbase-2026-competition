# 600080 · seekdb 全文索引优化

优化分词、倒排游标推进和生成列表达式，并在同一源文档内批量生成辅助索引记录。回归测试覆盖批写协议、排序和检索语义。

~~~bash
bash preliminary/checkout.sh 600080 ./seekdb-fts
cd seekdb-fts
python3 tools/regression/test_fts_batch_protocol.py \
  --compiler "$(command -v clang++)" --linker lld --out "$(mktemp -d)"
./build.sh release --init --make
~~~

按上游工具链说明配置 Linux 和 C++ 环境。启动构建出的独立 seekdb 实例，通过 OBD 部署后，在 `tools/deploy` 运行 `./obd.sh mysqltest -n test --suite fts_index`。 [驱动说明](https://github.com/oceanbase/seekdb/blob/5bce9e06d1281347ad61344e4b01fab9158c58a2/docs/developer-guide/zh/mysqltest.md)表达式缓存有独立 SQL 回归脚本，需先安装 PyMySQL，并创建空测试库。下例使用本地端口 2881 和测试库 `fts_test`。

~~~bash
python3 tools/regression/test_fts_output_expr_cache.py \
  --port 2881 --database fts_test --candidate-sha "$(git rev-parse HEAD)"
~~~

性能对照使用同机、同一语料和同一查询集，分别记录建索引和查询用时。

固定版本 `5480d5939d24c01624802c9b05787adca7226fd1`，赛时 **50/50**。归档补丁的 56 条变更路径已与固定版本核对。 [官方 FTS 题面](https://oceanbase.yuque.com/org-wiki-obtech-vh7w9r/hc3pio/za7cfo5cazcrihhq)
