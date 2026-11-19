# 部署与运行

在本题目录执行。需要 Git、Python≥3.10、Docker Compose≥2.24.4，以及可访问 GitHub、容器镜像仓库和 Python 包索引的网络。支持 Linux x86_64 或 Windows+WSL2 Docker Desktop；Dify 至少分配 4GiB 内存。部署者明确选择自己的模型 API，或在部署机运行固定免费 CPU 模型。

固定 Dify1.18.0 源码提交 `50abea97062110044f15d0e03ccecadd9ccc87ca`。镜像摘要见 `images.lock.txt`，后端 Python3.12、PowerContext1.2.0 的固定依赖见 `../database-detective/requirements-runtime.lock.txt`。

## 安装依赖

Linux：

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r runtime/requirements.txt
```

Windows PowerShell：

```powershell
python -m venv .venv
.venv/Scripts/python.exe -m pip install -r runtime/requirements.txt
```

下文使用 Linux Python 路径；Windows 将 `.venv/bin/python` 替换为 `.venv/Scripts/python.exe`。

## 选择部署者自己的模型 API

从自己的服务取得 OpenAI Chat Completions 兼容的 Base URL、准确模型 ID 和调用凭据。该服务需能从部署机的 Dify 插件容器访问，支持流式输出及用量返回。模型凭据与 Dify 应用 API Key、PowerContext 令牌分别管理。

```sh
.venv/bin/python runtime/configure_model.py --mode api --base-url https://your-provider.example/v1 --model your-real-model-id --api-key-env OB_LLM_API_KEY --context-size 8192 --max-tokens 384
```

把真实凭据放入当前进程的 `OB_LLM_API_KEY` 环境变量。命令仅保存地址、模型名和环境变量名称到受 Git 忽略的 `runtime/model.local.json`。Linux 可用 `read -rs OB_LLM_API_KEY; export OB_LLM_API_KEY` 隐藏输入；Windows 在自己的终端用 `Read-Host -AsSecureString` 读取后传给当前进程。生产部署使用部署者自己的秘密管理服务。

```sh
.venv/bin/python runtime/run_local.py
.venv/bin/python runtime/verify_runtime.py --output runtime/data/review-api-1.json
```

API 模式启动 Dify 和档案后端，不下载权重、不启动 CPU 模型、不等待本地模型健康入口。初始化器安装随包提供的固定官方签名插件，把所选 API 绑定到本应用专属模型别名，并在导入时将主 DSL 的 LLM 节点绑定到它。既有其他模型配置保留。重复验证复用该别名；轮换密钥时在 Dify 的该模型凭据设置中更新。

插件包位于 `runtime/vendor/`，版本、长度和 SHA256 固定在 `plugin.lock.json`。初始化先核对文件，再由 Dify 校验官方发布者签名和完整插件标识，使用本地包安装入口；保留 Dify 的签名验证。此步骤无需访问插件市场下载接口，插件自身 Python 依赖仍从包索引安装。上游 Apache-2.0 许可证和版权文本在 `runtime/licenses/DIFY-PLUGIN-APACHE-2.0.txt`，插件包保持原样。


## 选择部署机自己的免费 CPU 模型

```sh
.venv/bin/python runtime/configure_model.py --mode local
.venv/bin/python runtime/run_local.py
.venv/bin/python runtime/verify_runtime.py --output runtime/data/review-local-1.json
```

这一模式在部署机运行 Qwen2.5-1.5B-Instruct-GGUF Q4_K_M，不连接作者电脑或作者账号，不需要模型 API Key。额外需要 ModelScope 网络、约1.12GB权重及固定镜像存储，模型服务最多2CPU、1280MiB。权重长度和 SHA256 核对发布方值后才启用，异常下载保留。固定模型、llama.cpp 与权重摘要见 `model.lock.json`，许可证在 `licenses/`。Compose profile 为 `local-model`，由本模式显式启动。

启动器先诊断 Docker，再准备固定 Dify 源码和成对随机凭据，启动 API、worker 与档案服务。冷启动模型可能需要数十秒；验证器在本地模式等待真实健康状态。官方签名插件固定为 `langgenius/openai_api_compatible:0.0.73@4cf123ffaa4556f079bed6c47f3a462cc825504b859b183239e74eb19136a4b5`。

## 实际验证与交互

验证器实际执行原生 LLM、换新会话召回、用户隔离、更新设定及 SSE，并检查模型用量。它打印 `chat_url` 和 `console_url`；浏览器打开自己的 `chat_url` 即可体验。再次验证使用新的输出文件名，原记录保留。脱敏导出写入同名 `.export.yml`，主 `app.dsl.yml` 保持独立。导出模型别名来自当前部署；在另一台机器按上述步骤重新绑定。

默认应用身份在 `runtime/story.application.local.json`。同一 Dify 内创建独立验收应用可加 `--app-state runtime/review.application.local.json`，无需另启一套 Dify。

## 地址、身份和数据

默认项目 `ob-detective-local`，Web 只绑定 `127.0.0.1:18080`，档案健康入口 `127.0.0.1:18768`。Dify 经独立网络 `172.29.246.20:8768` 访问档案，SSRF 代理只放行该 /32 地址。CPU 模型使用同网络 `detective_story_model:8080`，不映射宿主机端口。

`sys.user_id` 决定玩家身份，`conversation_id` 与轮次生成重试身份。Service API 跨会话保持同一 `user` 并省略 `conversation_id`；不同 `user` 有独立档案。浏览器新对话保留本浏览器玩家身份。

凭据在受 Git 忽略的 `runtime/local.secrets.json`，实例配置、应用身份和模型别名映射也在受忽略的 `runtime/*.local.json`。保留这些文件和命名卷即可恢复。主 DSL 的 `detective_url` 与 `detective_token` 由初始化器按当前实例绑定。手动导入时使用自己的 `runtime/runtime-info.json` 地址和本机生成的 `DETECTIVE_TOKEN`，并在 LLM 节点选择自己的模型后发布。

## 自定义端口、停止与恢复

新检出目录先选择模型，再选择未占用的端口和子网启动：

```sh
.venv/bin/python runtime/run_local.py --project-name ob-detective-review --web-port 18081 --memory-port 18769 --subnet 172.29.247.0/24 --memory-ip 172.29.247.20
.venv/bin/python runtime/verify_runtime.py --output runtime/data/review-1.json
```

参数保存到该检出的局部配置，后续成对使用。停止默认项目：

```sh
docker compose --project-name ob-detective-local --env-file .runtime/dify-1.18.0/docker/.env -f .runtime/dify-1.18.0/docker/docker-compose.yaml -f runtime/local.override.yaml stop
```

自定义项目替换项目名。再次执行启动命令恢复；命名卷保留，长驻服务为 `unless-stopped`，一次性权限初始化为 `no`。切换 API 模式不会自动停止此前运行的本地模型；部署者可显式正常停止该单一服务来释放内存。

启动前 `docker info` 应返回服务端信息。实跑 Windows 为 Docker Desktop4.98.0；若 Desktop 自身报套接字初始化错误，先保全虚拟磁盘和配置，恢复 Docker 后再启动项目。
