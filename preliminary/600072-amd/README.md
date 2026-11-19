# 600072 · AMD 向量索引

基于冻结的 seekdb/hipVS V5 实现，统一 CAGRA 图参数并调整查询与资源复用。保留 FP32、L2 和上游快照格式。

~~~bash
bash preliminary/checkout.sh 600072 ./seekdb-amd
cd seekdb-amd
bash tools/hipvs_bridge/tests/run_host_tests.sh
(cd tools/hipvs_bridge/contest && python3 -m unittest -v test_contract test_execution)
~~~

GPU 构建需要 Linux、可用的 AMD GPU、ROCm 和题目要求的 hipVS 版本。脚本使用 `/opt/rocm` 与 `/opt/hipvs`。

~~~bash
bash tools/hipvs_bridge/contest/build_official.sh "$PWD/../amd-build"
~~~

数据准备和 SQL 计时入口见 `tools/hipvs_bridge/contest/prepare_data.py` 与 `run_sql_benchmark.py`。对照使用相同数据、线程预算和质量阈值。基准原始目录由运行者生成。

固定版本 `d2d1e332fb485d938d2e67a4873e47f828e3189f`，赛时 **20/20**；赛时官方对照建库 **3.472×**、查询 **4.241×**，质量门槛通过。归档复核对应 21 条变更路径，桥接层与 CPU 亲和性测试通过。 [官方 AMD 题面](https://oceanbase.yuque.com/org-wiki-obtech-vh7w9r/hc3pio/seebnbaoxot1b0tb) · [冻结 V5 基线](https://github.com/oceanbase/seekdb/commit/634888d9b037153fa143d2c913ba4b25503e1d62)
