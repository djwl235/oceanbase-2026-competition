# 600073 · 阶跃星辰课程证据库

浏览器端生成向量，seekdb 执行向量与全文候选检索，界面支持文档导入、集合隔离和原文回查。模型使用固定修订的 MiniLM，提供 WebGPU FP16 与 WASM INT8 运行方式。

需要 Node.js 22.12+、支持 WebGPU 或 WASM 的浏览器以及 seekdb 1.4。

~~~bash
npm ci
npm run prepare-model
npm run server
~~~

数据库默认使用本地 `127.0.0.1:2881`。按实际实例设置 `SEEKDB_HOST`、`SEEKDB_PORT`、`SEEKDB_USER`、`SEEKDB_PASSWORD` 和 `SEEKDB_DATABASE`。另开终端运行 `npm run dev`，打开 `http://127.0.0.1:5176`，加载模型并导入页面的样例课程卡片。通过 `?device=wasm` 可测试 WASM。

~~~bash
node --test test/domain.test.mjs
npm run build
npm run smoke
~~~

归档复测通过 6 项规则测试和 Vite 生产构建。最后一条命令需要运行中的 seekdb 服务。赛时 **20/20**，原验证覆盖真实浏览器 WebGPU/FP16、WASM/q8 与 seekdb 写入和检索。 [模型卡](https://huggingface.co/Xenova/all-MiniLM-L6-v2) · [官方题面](https://oceanbase.yuque.com/org-wiki-obtech-vh7w9r/hc3pio/kw9wfx4bu9pyvat9)
