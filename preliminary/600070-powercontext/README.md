# 600070 · PowerContext

公开补丁包含来源采集、检索、上下文与记忆处理的实现，以及队伍的回归测试。上游自测使用本地数据和嵌入式 seekdb。

~~~bash
bash preliminary/checkout.sh 600070 ./powercontext
cd powercontext
make -C competition install
make -C competition test
PYTHONPATH="$PWD/src" PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 \
  competition/.venv/bin/python -m pytest -q tests/member
~~~

需要 Linux x86-64、Python 3.12、uv 和 Make。可在 `competition/` 单独运行下列目标。

| 子题 | 命令 |
| --- | --- |
| 参赛仓库准备 | `make check-baseline` |
| CSV 行级采集 | `make test-csv` |
| Pi 会话恢复 | `make test-pi` |
| PDF 证据检索 | `make test-pdf` |
| HTTP 重排 | `make test-rerank` |
| 增量上下文传输 | `make test-incremental` |
| 新来源数量触发 | `make test-count-trigger` |
| Embedding 合并与缓存 | `make test-embedding` |
| 来源生命周期管理 | `make test-lifecycle` |
| 原文证据选择 | `make test-evidence` |
| 单 SQL 混合检索 | `make test-hybrid` |

固定版本 `85917a76e9899975272aae1dd6827d8ca85c20be`，赛时 **240/240**，含仓库准备。本次从公开基线还原后，10 组共 **95 项**公开用例均通过。混合检索组首次在 WSL 上启动嵌入式 seekdb 时失败，在新的临时目录中单独复跑通过。

若仅需复跑该组，在产品目录使用一个新的 Linux 临时目录。

~~~bash
TMPDIR="$(mktemp -d)" make -C competition test-hybrid
~~~

保留 [上游许可](UPSTREAM-LICENSE) 和 [源码来源声明](THIRD_PARTY_NOTICES.md)。 [上游公开题面和自测](https://github.com/oceanbase/powercontext/tree/dab240063bfcfa7917898dc44da4baadb3747bd0/competition)
