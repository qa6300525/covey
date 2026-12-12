-- 数据约定 v83（纯管家与全部动态拆分、turns 分房与时间线索引、跨端分房阅读水位表 room_read_state）：
--   1. 新建 room_read_state 表与 _updated_at 索引，存储纯管家、各方向负责人与全部动态的跨端阅读水位；
--   2. turns 补 feed_scopes GIN 索引 idx_turns_feed_scopes 与 room_at 倒序部分索引 idx_turns_room_at；
--   3. 为 room_read_state 开启 RLS，授予 service_role 全权与主人本人 authenticated 读写权限。
-- 兼容 PostgreSQL 17.5（妙搭线上库）与 PGlite 18.7（自托管），所有语句可重复执行。
-- 已有的妙搭部署：运行 web/deploy/miaoda/deploy.py --yes 会自动按顺序执行 migrations/ 并替换 <OWNER_UID> 后发布到 online。
-- 撤回：
--   DROP TABLE IF EXISTS room_read_state;
--   DROP INDEX IF EXISTS idx_turns_feed_scopes;
--   DROP INDEX IF EXISTS idx_turns_room_at;
-- 自托管不用手工跑这段：服务启动时按 server/selfhost/schema.ts 自动补齐。
BEGIN;
CREATE TABLE IF NOT EXISTS room_read_state (
  room_key varchar(160) PRIMARY KEY,
  turn_key varchar(160) NOT NULL DEFAULT '',
  read_at double precision NOT NULL DEFAULT 0,
  _created_at TIMESTAMP(3) WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
  _created_by user_profile DEFAULT (CASE WHEN current_setting('app.user_id', TRUE) = '' THEN NULL ELSE concat('(', current_setting('app.user_id', TRUE), ')')::user_profile END),
  _updated_at TIMESTAMP(3) WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
  _updated_by user_profile DEFAULT (CASE WHEN current_setting('app.user_id', TRUE) = '' THEN NULL ELSE concat('(', current_setting('app.user_id', TRUE), ')')::user_profile END)
);
COMMENT ON TABLE room_read_state IS '网页分房阅读水位（纯管家、各方向负责人、全部动态），用于电脑与手机跨端同步未读分界线与计数';
CREATE INDEX IF NOT EXISTS idx_room_read_state_touched ON room_read_state(_updated_at);
CREATE INDEX IF NOT EXISTS idx_turns_feed_scopes ON turns USING GIN ((data->'feed_scopes')) WHERE jsonb_typeof(data->'feed_scopes') = 'array';
CREATE INDEX IF NOT EXISTS idx_turns_room_at ON turns(((data->>'room_at')::double precision) DESC) WHERE jsonb_typeof(data->'room_at') = 'number';
ALTER TABLE room_read_state ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS service_role_bypass_policy ON room_read_state;
CREATE POLICY service_role_bypass_policy ON room_read_state TO service_role USING (true);
DROP POLICY IF EXISTS "只有主人能读写" ON room_read_state;
CREATE POLICY "只有主人能读写" ON room_read_state AS PERMISSIVE FOR ALL TO authenticated USING (current_setting('app.user_id', TRUE) = '<OWNER_UID>') WITH CHECK (current_setting('app.user_id', TRUE) = '<OWNER_UID>');
COMMIT;
