# 600071 · seekdb 基础实践

包括部署、公开 Fork 与官方仓库 PR 三项实践，赛时 **30/30**。队伍使用 seekdb 1.4.0.0 的 Ubuntu 22.04 包，实际执行 `SELECT 1` 并读回引擎版本。

## 启动和验证

按上游部署说明安装 seekdb 1.4，使用新数据目录。若只需要体验 SQL，可用上游容器快速启动。

~~~bash
docker run -d --name seekdb-practice -p 127.0.0.1:2881:2881 \
  -v seekdb-practice-data:/var/lib/oceanbase oceanbase/seekdb:latest
mysql -h 127.0.0.1 -P 2881 -u root -p -e 'SELECT 1; SELECT VERSION();'
~~~

容器使用当前公开镜像，复核历史版本时选用 1.4 的安装包。第一次连接使用自己实例的密码。部署 UUID 由引擎初始化后生成。Fork 和 PR 操作按公开题面在自己的账号中完成。 [官方安装说明](https://github.com/oceanbase/seekdb#quick-start) · [部署题](https://oceanbase.yuque.com/org-wiki-obtech-vh7w9r/hc3pio/lz6ixow11mar233g) · [Fork 与 PR](https://oceanbase.yuque.com/org-wiki-obtech-vh7w9r/hc3pio/xom0q8ni2ow8t9py)
