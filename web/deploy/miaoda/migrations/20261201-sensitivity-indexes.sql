-- T1082（网页与手机版操作灵敏度）：只加三个索引，不动表结构和数据。新服务端不依赖它们（先发代码不会坏），跑完以后查得更快：
--   idx_turns_topic_seq：话题的最近几轮、快照里每个话题的最新一轮。现网库早就有，schema.sql 和迁移里漏记了，补上防新建、重建的库丢了它
--                        （库里已有时 IF NOT EXISTS 什么都不做）；
--   idx_projects_touched：快照的专项增量（?since=&pinc=1）按 _updated_at 找改过的专项；
--   idx_turns_relayed：大厅里发到私聊的话题结论只收 relayed_at 是数的行（几百行），以前每 2 秒整表扫一遍 turns（约 1 万行，61–85 毫秒）。
--     条件写 jsonb_typeof(...) = 'number' 而不是 IS NOT NULL：不是数的 relayed_at 进不了索引，写入不会因为转换出错失败；
--     服务端查询写的是同一个条件（workbench.room.ts 的 RELAYED），才用得上它。
-- turns 约 1 万行、全在共享缓冲区里，部分索引只收几百行，建索引是毫秒级，所以和 T876 一样放在事务里（事务里不能 CONCURRENTLY）。
-- 已有的妙搭部署：在 dev 环境执行，再发布到 online（多环境应用 online 禁 DDL）：
--   lark-cli apps +db-execute --app-id <应用> --environment dev --sql - --yes < migrations/20261201-sensitivity-indexes.sql
--   lark-cli apps +db-env-diff --app-id <应用>        # 只应看到这三个索引（idx_turns_topic_seq 现网已有时只看到后两个）
--   lark-cli apps +db-env-migrate --app-id <应用> --yes
--   注意：发布网页（+release-create）时平台也会把 dev 上待发布的结构变更一起发到 online，dev 执行后发网页前先看 +db-env-diff。
-- 撤回（新服务端照样能用，只是慢回去）：DROP INDEX IF EXISTS idx_projects_touched; DROP INDEX IF EXISTS idx_turns_relayed;
--   idx_turns_topic_seq 是现网原有的，不要删。
-- 自托管不用跑这段：服务启动时按 server/selfhost/schema.ts 自己补上。
BEGIN;
CREATE INDEX IF NOT EXISTS idx_turns_topic_seq ON turns(topic_key, seq DESC);
CREATE INDEX IF NOT EXISTS idx_projects_touched ON projects(_updated_at);
CREATE INDEX IF NOT EXISTS idx_turns_relayed ON turns(((data->>'relayed_at')::double precision) DESC) WHERE jsonb_typeof(data->'relayed_at') = 'number';
COMMIT;
