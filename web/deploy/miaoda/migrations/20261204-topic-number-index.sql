-- 数据约定 v68（搜索按会话聚合）：只加一个索引，不动表结构和数据。搜索按话题号找（T514、纯数字 514）时用；新服务端不依赖它（先发代码不会坏），
-- topics 只有近 30 天的话题（一千来行），没有它也是整表扫一遍、毫秒级，所以老库不急着跑，新建、重建的库由 schema.sql 带上。
-- 已有的妙搭部署要补时：在 dev 环境执行，再发布到 online（多环境应用 online 禁 DDL）：
--   lark-cli apps +db-execute --app-id <应用> --environment dev --sql - --yes < migrations/20261204-topic-number-index.sql
--   lark-cli apps +db-env-diff --app-id <应用>        # 只应看到这一个索引
--   lark-cli apps +db-env-migrate --app-id <应用> --yes
-- 撤回：DROP INDEX IF EXISTS idx_topics_number;
BEGIN;
CREATE INDEX IF NOT EXISTS idx_topics_number ON topics(number);
COMMIT;
