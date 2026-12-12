-- 数据约定 v76（单调版本 ver、删除墓碑表与 turns ended_at 索引）：
--   1. projects、topics、turns、questions、collabs 补单调版本列 ver（bigint NOT NULL DEFAULT 0），防止旧批晚到覆盖新状态；
--   2. turns 补 ended_at 部分表达式索引 idx_turns_ended_at，匹配 workbench.stats.ts 的近 24 小时交付查询，避免整表解压 data；
--   3. 新建轻量删除墓碑表 sync_tombstones 及时间/话题索引，供快照与轮次增量把删除事件传给浏览器。
-- 兼容 PostgreSQL 17.5（妙搭线上库）与 PGlite 18.7（自托管），所有语句可重复执行。
-- 已有的妙搭部署：运行 web/deploy/miaoda/deploy.py --yes 会自动按顺序执行 migrations/ 并替换 <OWNER_UID> 后发布到 online；
--   也可在 dev 环境手工执行（先将 <OWNER_UID> 换为主人的妙搭用户 ID），再发布到 online（多环境应用 online 禁 DDL），或运行 deploy.py --reapply-schema：
--   sed "s/<OWNER_UID>/<主人的妙搭用户ID>/g" migrations/20261206-sync-ver-tombstones-ended-at.sql | lark-cli apps +db-execute --app-id <应用> --environment dev --sql - --yes
--   lark-cli apps +db-env-diff --app-id <应用>
--   lark-cli apps +db-env-migrate --app-id <应用> --yes
-- 撤回：
--   DROP TABLE IF EXISTS sync_tombstones;
--   DROP INDEX IF EXISTS idx_turns_ended_at;
--   ALTER TABLE projects DROP COLUMN IF EXISTS ver;
--   ALTER TABLE topics DROP COLUMN IF EXISTS ver;
--   ALTER TABLE turns DROP COLUMN IF EXISTS ver;
--   ALTER TABLE questions DROP COLUMN IF EXISTS ver;
--   ALTER TABLE collabs DROP COLUMN IF EXISTS ver;
-- 自托管不用手工跑这段：服务启动时按 server/selfhost/schema.ts 自动补齐。
BEGIN;
ALTER TABLE projects ADD COLUMN IF NOT EXISTS ver bigint NOT NULL DEFAULT 0;
ALTER TABLE topics ADD COLUMN IF NOT EXISTS ver bigint NOT NULL DEFAULT 0;
ALTER TABLE turns ADD COLUMN IF NOT EXISTS ver bigint NOT NULL DEFAULT 0;
ALTER TABLE questions ADD COLUMN IF NOT EXISTS ver bigint NOT NULL DEFAULT 0;
ALTER TABLE collabs ADD COLUMN IF NOT EXISTS ver bigint NOT NULL DEFAULT 0;
CREATE INDEX IF NOT EXISTS idx_turns_ended_at ON turns(((data->>'ended_at')::double precision) DESC) WHERE jsonb_typeof(data->'ended_at') = 'number';
CREATE TABLE IF NOT EXISTS sync_tombstones (
  entity_type varchar(16) NOT NULL,
  entity_key varchar(160) NOT NULL,
  topic_key varchar(128),
  ver bigint NOT NULL DEFAULT 0,
  deleted_at TIMESTAMP(3) WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
  _created_at TIMESTAMP(3) WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
  _created_by user_profile DEFAULT (CASE WHEN current_setting('app.user_id', TRUE) = '' THEN NULL ELSE concat('(', current_setting('app.user_id', TRUE), ')')::user_profile END),
  _updated_at TIMESTAMP(3) WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
  _updated_by user_profile DEFAULT (CASE WHEN current_setting('app.user_id', TRUE) = '' THEN NULL ELSE concat('(', current_setting('app.user_id', TRUE), ')')::user_profile END),
  PRIMARY KEY (entity_type, entity_key)
);
CREATE INDEX IF NOT EXISTS idx_sync_tombstones_deleted_at ON sync_tombstones(deleted_at);
CREATE INDEX IF NOT EXISTS idx_sync_tombstones_topic ON sync_tombstones(topic_key, deleted_at) WHERE topic_key IS NOT NULL;
ALTER TABLE sync_tombstones ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS service_role_bypass_policy ON sync_tombstones;
CREATE POLICY service_role_bypass_policy ON sync_tombstones TO service_role USING (true);
DROP POLICY IF EXISTS "只有主人能看" ON sync_tombstones;
CREATE POLICY "只有主人能看" ON sync_tombstones AS PERMISSIVE FOR SELECT TO authenticated USING (current_setting('app.user_id', TRUE) = '<OWNER_UID>');
COMMIT;
