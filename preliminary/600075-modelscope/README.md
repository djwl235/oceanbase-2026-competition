# 600075 · ModelScope 课程证据 Skill

[Skill](SKILL.md) 通过课程资料服务检索并回查原文，按文档 ID、版本和段号验证引用。样例为项目自带的课程短文。

Linux x86-64 和 Python 3.12 可使用嵌入式 seekdb。在本目录运行以下命令。

~~~bash
python3.12 -m venv .venv
.venv/bin/python -m pip install pymysql==1.2.0 pylibseekdb==1.3.0.post4
export COURSE_SEEKDB_PATH="$(mktemp -d)"
.venv/bin/python service/course_search.py serve
~~~

另开终端运行客户端，默认连接本机 8766 端口。

~~~bash
curl --fail -H 'Content-Type: application/json' \
  --data-binary @examples/course-note.json http://127.0.0.1:8766/documents
python scripts/course_evidence.py health
python scripts/course_evidence.py search "两阶段提交 阻塞" --topk 3
~~~

赛时 **20/20**。归档复测通过嵌入式 seekdb 入库、HTTP 检索和完整证据回查。 [官方题面](https://oceanbase.yuque.com/org-wiki-obtech-vh7w9r/hc3pio/bt7u0qwwz84gt48g)
