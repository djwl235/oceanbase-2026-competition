# 课程检索规格 v2（当前有效）

course filter 任务：search_courses(records, query, course_code=None) 必须按 course_code 精确相等筛选；未知课程返回空结果。
未指定课程时保留原 keyword 检索和输入顺序。query 使用 Unicode casefold 的字面子串，百分号和下划线没有通配符含义。空白 query 抛 ValueError。
本次只修改 catalog.py/search_courses，不能改测试或替换原始记录。
