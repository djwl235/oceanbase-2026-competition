# 600077 · MiniMax 规格驱动开发

用 seekdb 保存可检索的项目规格，用 PowerContext 保存跨进程工作状态。模型以版本化规格和可回查证据生成变更，工作流校验路径和补丁范围。

使用 Linux x86-64、Python 3.12 和 uv。在本目录运行。

~~~bash
uv venv --python 3.12 .venv
uv pip sync --python .venv/bin/python requirements.txt
.venv/bin/python -m pytest -q tests
work="$(mktemp -d)"
.venv/bin/python -m sdd_context --backend seekdb --embedded "$work/seekdb" \
  demo --output "$work/run"
PYTHONPATH=. .venv/bin/python scripts/verify_native_restart.py \
  --run "$work/run" --embedded "$work/seekdb"
~~~

CLI 入口为 `.venv/bin/python -m sdd_context --help`。本地重启验证不调用付费接口。需进行模型接入时，使用自己的 MiniMax 服务，在环境中设置 `MINIMAX_API_KEY`、`MINIMAX_MODEL` 和可选的 `MINIMAX_BASE_URL`，然后在已导入工程上选择 `--provider minimax-http` 并执行 `run`。确认要调用真实接口时设置 `MINIMAX_ALLOW_PAID=1`。

赛时 **20/20**。公开目录的 35 项自动测试通过，真实 seekdb 与 PowerContext 重启复核通过 7 项。历史验收包含真实 seekdb、PowerContext 和 MiniMax 模型链路。 [官方题面](https://oceanbase.yuque.com/org-wiki-obtech-vh7w9r/hc3pio/qlqnoryzrs7gtqbw)
