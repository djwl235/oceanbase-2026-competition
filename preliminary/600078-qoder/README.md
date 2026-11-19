# 600078 · 拾证 Study Workbench

本地网页支持资料导入、按课程检索、证据原文回查和复习卡。seekdb 为资料及复习卡提供持久化。

## 启动

在自己的 seekdb 实例创建空数据库 `qoder_study_workbench`。在本目录运行。

~~~bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
export SEEKDB_HOST=127.0.0.1 SEEKDB_PORT=2881
export SEEKDB_USER=root SEEKDB_DATABASE=qoder_study_workbench
.venv/bin/python app.py --host 127.0.0.1 --port 8770
~~~

有密码的实例通过 `SEEKDB_PASSWORD` 提供。打开 `http://127.0.0.1:8770`，导入 `example.json`，检索例文并从命中片段建立复习卡。

~~~bash
.venv/bin/python -m unittest discover -v -s tests -t .
~~~

归档复测通过 25 项 HTTP 与存储接口测试，真实数据库验证按上述页面步骤运行。赛时 **20/20**，原有验收包含真实 seekdb 与浏览器交互。 [官方题面](https://oceanbase.yuque.com/org-wiki-obtech-vh7w9r/hc3pio/uygu3273xzlrcmrm)
