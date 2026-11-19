# 600069 · seekdb SQL 扩展

实现 AI 函数的类型检查、供应方请求和批量结果校验，支持文件表函数、模式推断及原子 CSV 导入，并为 AI 列提供持久化任务、重试和事务内严格读取。

## 构建和验证

在公开归档根目录运行。构建机使用 Linux，按上游工具链文档配置 C++、CMake 和 Rust。 [固定上游工具链说明](https://github.com/oceanbase/seekdb/blob/5bce9e06d1281347ad61344e4b01fab9158c58a2/docs/developer-guide/zh/toolchain.md)

~~~bash
bash preliminary/checkout.sh 600069 ./seekdb-sql
cd seekdb-sql
./build.sh release --init --make
~~~

二进制位于 `build_release/src/observer/seekdb`。按上游说明通过 OBD 部署该二进制，测试实例名使用 `test`。模型用例依照题面和用例配置本地或兼容服务。 [部署步骤](https://github.com/oceanbase/seekdb/blob/5bce9e06d1281347ad61344e4b01fab9158c58a2/docs/developer-guide/zh/build-and-run.md) · [mysqltest 驱动](https://github.com/oceanbase/seekdb/blob/5bce9e06d1281347ad61344e4b01fab9158c58a2/docs/developer-guide/zh/mysqltest.md) · [AI 函数题面](https://oceanbase.yuque.com/org-wiki-obtech-vh7w9r/hc3pio/psu9fks8dexldoum)

~~~bash
cd tools/deploy
for suite in ai_function file_sql ai_column; do
  ./obd.sh mysqltest -n test --suite "$suite" || exit
done
~~~

队伍固定源码 `1412f7e4e80f53dbf10902dad1c7aae82caadc5b`，赛时 **160/160**。公开补丁的 78 条变更路径与该版本逐项核对。
