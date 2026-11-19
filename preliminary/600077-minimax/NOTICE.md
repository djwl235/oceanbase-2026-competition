# 来源与范围

- 正式生态基线：`https://github.com/oceanbase/powercontext`，`2026-competition-ecosystem`，本地基线 `d647275c308e09b7b623f322a26f5c4e85734fb0`。
- PowerContext 运行产品依赖：官方 commit `dab240063bfcfa7917898dc44da4baadb3747bd0`；固定环境依赖清单来自该官方比赛版本的 `competition/requirements.txt`，原样保存为 `requirements-runtime-lock.txt`。
- 学习参考：`https://github.com/Terrified-of-Logic/PowerContext-ans` 的 `2026-competition-ecosystem:minimax/`，实际参考分支 SHA `e145f51ad4a5851c5e1878335baf272e7c9984f2`；研究其资料导入、任务上下文和状态联动方案。
- 本模块按本队课程检索场景实现版本状态、参数 SQL、哈希绑定验证、原生 SDK journal、受限源码提案和独立测试，未使用参考仓库的模型响应、usage 或运行报告作为本队证据。
- 课程业务样例和离线候选为本地构造的测试代码；`fixtures/completed_catalog.py` 明确不是 MiniMax 生成。
- 依赖保留各自许可证；未复制参考仓库的业务实现或参考运行材料。
