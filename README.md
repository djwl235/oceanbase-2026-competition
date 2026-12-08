# 2026 OceanBase 数据库大赛复现归档

**雏草姬万岁** · **Liangyu Kong** · **东北大学计算机科学与工程学院**

这是单独的公开复现仓库，收录初赛 11 题和加赛 MiniVectorDB 的复现入口，初赛正式总分为 **620/620**。生态项目可从各自目录运行，内核项目使用固定上游提交和源码补丁还原。 [赛事主页](https://open.oceanbase.com/train/detail/21)

## 比赛排名

2026 年 12 月 8 日从 OceanBase 官方榜单核对，队伍为 **雏草姬万岁**（东北大学）。

| 榜单 | 名次 | 得分 |
| --- | --- | --- |
| 初赛全国英雄榜 | 第 **208** 位 / 922 队 | **620.000 / 620** |
| 加赛综合榜（暂定） | 并列第 **85** 名 / 261 队 | **635.5**（初赛 620 ＋ 加赛 15.5） |

### 初赛全国英雄榜

榜单截图中的红框标出本队第 208 位、620.000 分和学校。 [官方初赛榜单记录](https://openwebapi.oceanbase.com/api/techcamp/testplatform/score/queryCompetitionScoreList?rpcFromType=0&pageNo=208&pageSize=1&campId=21&scoreType=0)

![初赛全国英雄榜第 208 位，雏草姬万岁，东北大学，620.000 分](assets/rankings/2026-12-08/preliminary-leaderboard.png)

### 加赛综合榜

官方接口的综合名次为第 85，性能单项第 50，结果序号 3836，榜单状态为暂定。 [官方加赛榜单记录](https://openwebapi.oceanbase.com/api/techcamp/testplatform/playoff/leaderboard?questionId=600081&board=combined&pageNo=86&pageSize=1) · [加赛规则](https://ask.oceanbase.com/t/topic/35653700)

![加赛综合榜暂定第 85，初赛 620 加赛 15.5 综合 635.5](assets/rankings/2026-12-08/playoff-leaderboard.jpg)

## 比赛分工与团队成果

课程报告将已完成的初赛 11 题和加赛成果分成三组。每人负责一组的技术说明、证据核对和答辩，每组包含四项成果，按 **1/3** 登记团队成果申请份额。

| 参赛成员 | 负责的比赛成果 | 团队成果申请份额 |
| --- | --- | ---: |
| 张柏梁 `djwl235` | **数据库功能与加赛引擎**<br>① [seekdb SQL 扩展](preliminary/600069-seekdb-sql/)<br>② [seekdb 基础实践](preliminary/600071-seekdb-practice/)<br>③ [MiniVectorDB 的 SQL 与 JSON Lines 协议](playoff/minivectordb.md#构建与运行)<br>④ [MiniVectorDB 的事务与崩溃恢复](playoff/minivectordb.md#验证) | **1/3** |
| 孔梁宇 `yumingjs` | **上下文、索引与检索性能**<br>① [PowerContext 核心与 PDF 检索](preliminary/600070-powercontext/)<br>② [AMD 向量索引](preliminary/600072-amd/)<br>③ [seekdb 全文索引优化](preliminary/600080-seekdb-fts/)<br>④ [MiniVectorDB 精确 Top-K 与 PGO](playoff/minivectordb.md) | **1/3** |
| 张苗苗 | **生态应用与 Prompt 实验**<br>① [Dify](preliminary/600076-dify/)与 [MiniMax](preliminary/600077-minimax/)<br>② [阶跃星辰](preliminary/600073-stepfun/)与[高德地图](preliminary/600074-gaode/)<br>③ [ModelScope](preliminary/600075-modelscope/)与 [Qoder](preliminary/600078-qoder/)<br>④ [加赛 Prompt 专项实验](playoff/minivectordb.md#prompt-专项实验) | **1/3** |

表中列的是课程汇报分工。赛时个人的开发、评测和合并记录按原始提交与 PR 核对。加赛 Prompt 实验 PR 由 `yumingjs` 提交、`djwl235` 合并。seekdb SQL 扩展与 MiniVectorDB 的相关实现保留原 Git 作者名 `djwl`。

成员可使用自己的 GitHub 账号提交赛时工作说明，也可补充赛后复现记录或榜单核对记录。材料放在 `competition-contributions/`，注明实际工作日期及可查证据。PR 合并到 `main` 后可从原提交查到作者。团队赛事成绩见上方榜单，公开归档贡献见本仓库的提交和 PR。 [公开归档 PR](https://github.com/yumingjs/oceanbase-2026-competition/pulls?q=is%3Apr)

## 初赛

| 题号 | 题目与入口 | 运行方式 | 验证结果 |
| --- | --- | --- | --- |
| 600069 | [seekdb SQL 扩展](preliminary/600069-seekdb-sql/) | 应用补丁，构建 seekdb，逐组运行 AI 函数、文件 SQL 和 AI 列用例 | 赛时 160/160，归档补丁校验通过 |
| 600070 | [PowerContext](preliminary/600070-powercontext/) | 应用补丁，运行 10 组公开代码自测 | 赛时 240/240，复测 95 项通过 |
| 600071 | [seekdb 基础实践](preliminary/600071-seekdb-practice/) | 启动独立 seekdb 实例，运行 SQL 并查看公开协作流程 | 赛时 30/30，原生实例 SQL 和版本读取通过 |
| 600072 | [AMD 向量索引](preliminary/600072-amd/) | 应用补丁，运行 CPU 契约测试。GPU 构建使用 ROCm 与 hipVS | 赛时 20/20，桥接层 CPU 测试通过 |
| 600073 | [阶跃星辰](preliminary/600073-stepfun/) | 安装依赖，下载固定模型，启动浏览器和 seekdb 服务 | 赛时 20/20，复测 6 项和 Vite 构建通过 |
| 600074 | [高德地图](preliminary/600074-gaode/) | 在有高德地图工具的环境加载 Skill | 赛时 20/20 |
| 600075 | [ModelScope](preliminary/600075-modelscope/) | 启动课程资料服务，导入样例后运行 Skill 客户端 | 赛时 20/20，复测真实 seekdb 与 HTTP 原文回查通过 |
| 600076 | [Dify · 异界档案馆](preliminary/600076-dify/) | 启动 Dify、档案服务和本地 CPU 模型，运行端到端验证器 | 赛时 20/20，主 DSL 与后端复测 10 项通过 |
| 600077 | [MiniMax](preliminary/600077-minimax/) | 运行 seekdb 与 PowerContext 的上下文重启验证，按需接入 MiniMax API | 赛时 20/20，复测 35 项通过 |
| 600078 | [Qoder](preliminary/600078-qoder/) | 创建数据库并启动资料检索与复习卡网页 | 赛时 20/20，复测 25 项通过 |
| 600080 | [seekdb 全文索引优化](preliminary/600080-seekdb-fts/) | 应用补丁，运行批写回归和全文索引用例 | 赛时 50/50，归档补丁校验通过 |

## 加赛

| 题目与入口 | 运行方式 | 验证结果 |
| --- | --- | --- |
| [MiniVectorDB · 600081](playoff/minivectordb.md) | 在仓库根目录使用 CMake 或 Docker 构建，通过 JSON Lines 执行 SQL 和向量检索 | CMake、PGO、官方公开用例 20/20 和崩溃恢复通过 |
| [MiniVectorDB · 性能与 Prompt 实验](playoff/minivectordb.md#prompt-专项实验) | 使用固定随机种子的合成负载和公开用例复核查询正确性、性能及持久化 | 精确检索与 Python 暴力搜索抽查一致 |

各题页面注明构建要求、具体命令与验证范围。平台原始回执、账号配置和开发记录由队伍单独存档。贡献归属和上游许可见 [版权声明](COPYRIGHT.md)。
