# 600076 · Dify 异界档案馆

Dify Chatflow 负责每轮冒险。流程读取当前玩家的历史设定，调用模型生成故事，再由 PowerContext 将确认的玩家设定和结果写入档案。玩家打开新对话后仍可回查自己的历史设定。

## 自部署

在本目录运行。需要 Linux x86-64 或 WSL2、Python 3.10+、可用的 Docker Compose 2.24.4+，以及约 4 GiB 以上容器内存。第一次运行从公开源取得 Dify、容器镜像和约 1.12 GB 的 CPU 模型权重。

~~~bash
python3 -m venv .venv
.venv/bin/python -m pip install -r runtime/requirements.txt
.venv/bin/python runtime/configure_model.py --mode local
.venv/bin/python runtime/run_local.py
.venv/bin/python runtime/verify_runtime.py --output runtime/data/first-run.json
~~~

默认模式运行量化 Qwen2.5-1.5B 模型，部署者无需模型账号。打开验证器输出的 `chat_url` 体验。将物品设定为“我带着一把铜钥匙”，打开新对话并询问“你还记得我带了什么物品吗？”核对回查引用与档案版本。更多配置、停止和恢复步骤见 [运行手册](runtime/README.md)。

## 检查和来源

~~~bash
.venv/bin/python -m pip install -r database-detective/requirements.txt
.venv/bin/python -m pytest -q database-detective/test_game.py database-detective/test_http.py
~~~

本轮 Python 3.12 下 10 项通过，覆盖主 DSL 代码节点、HTTP 边界和 PowerContext SQLite 状态。完整部署验证走 Dify 原生模型、流式响应、跨对话回查、玩家隔离和服务恢复。

比赛版本 `00d32f4ac885fef87983151c0275d1a682f10436` 获 **20/20**。归档保留主 DSL、运行脚本和签名插件，测试入口指向同一份主 DSL。Dify 固定为 1.18.0，模型与插件锁定信息位于 `runtime/`。 [官方题面](https://oceanbase.yuque.com/org-wiki-obtech-vh7w9r/hc3pio/lhfslihtnnb8yqh6)
