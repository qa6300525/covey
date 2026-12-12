-- 网页工作台的 12 张表（妙搭全栈应用的库）。由 deploy.py 执行，不要手工改了再执行。
--
-- 谁能看：
--   service_role（应用服务端：Covey 经开放接口推数据、取发件箱，网页 /api 背后的系统账号）全权；
--   登录的人只认用户本人：app.user_id 等于用户的妙搭用户 ID（<OWNER_UID>，部署时由 deploy.py 用
--   lark-cli apps +user-id-convert 换出来填进去）。只有 outbox（网页发出去的话）、附件两张表和 room_read_state（分房阅读水位）用户能写，
--   其余的表用户本人只能读；不给 anon，也不给别的登录账号。
-- 平台约定：每张表带四个审计列（_created_at、_created_by、_updated_at、_updated_by）；表名不带 schema 前缀；
--   +db-execute 只在第一句是 BEGIN 时把整段当一个事务，所以 deploy.py 执行前会去掉整行注释，并检查首句是 BEGIN、末句是 COMMIT。
-- 重复执行安全：表和索引用 IF NOT EXISTS，策略先 DROP POLICY IF EXISTS 再建。
BEGIN;

CREATE TABLE IF NOT EXISTS projects (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  key varchar(128) NOT NULL UNIQUE,
  title text NOT NULL DEFAULT '',
  status varchar(16) NOT NULL DEFAULT '在做',
  rev varchar(64) NOT NULL DEFAULT '',
  ver bigint NOT NULL DEFAULT 0,
  data jsonb NOT NULL DEFAULT '{}'::jsonb,
  updated_at double precision NOT NULL DEFAULT 0,
  _created_at TIMESTAMP(3) WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
  _created_by user_profile DEFAULT (CASE WHEN current_setting('app.user_id', TRUE) = '' THEN NULL ELSE concat('(', current_setting('app.user_id', TRUE), ')')::user_profile END),
  _updated_at TIMESTAMP(3) WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
  _updated_by user_profile DEFAULT (CASE WHEN current_setting('app.user_id', TRUE) = '' THEN NULL ELSE concat('(', current_setting('app.user_id', TRUE), ')')::user_profile END)
);
COMMENT ON TABLE projects IS 'Covey 推来的专项';
-- 快照的专项增量（?since=&pinc=1）按它找改过的专项（T1082）
CREATE INDEX IF NOT EXISTS idx_projects_touched ON projects(_updated_at);
ALTER TABLE projects ADD COLUMN IF NOT EXISTS ver bigint NOT NULL DEFAULT 0;

CREATE TABLE IF NOT EXISTS topics (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  key varchar(128) NOT NULL UNIQUE,
  project_key varchar(128),
  number integer,
  title text NOT NULL DEFAULT '',
  state varchar(16) NOT NULL DEFAULT '空闲',
  unseen boolean NOT NULL DEFAULT false,
  rev varchar(64) NOT NULL DEFAULT '',
  ver bigint NOT NULL DEFAULT 0,
  data jsonb NOT NULL DEFAULT '{}'::jsonb,
  updated_at double precision NOT NULL DEFAULT 0,
  latest_summary jsonb,
  _created_at TIMESTAMP(3) WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
  _created_by user_profile DEFAULT (CASE WHEN current_setting('app.user_id', TRUE) = '' THEN NULL ELSE concat('(', current_setting('app.user_id', TRUE), ')')::user_profile END),
  _updated_at TIMESTAMP(3) WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
  _updated_by user_profile DEFAULT (CASE WHEN current_setting('app.user_id', TRUE) = '' THEN NULL ELSE concat('(', current_setting('app.user_id', TRUE), ')')::user_profile END)
);
COMMENT ON TABLE topics IS 'Covey 推来的话题（含管家和专项负责人）';
CREATE INDEX IF NOT EXISTS idx_topics_project_key ON topics(project_key);
CREATE INDEX IF NOT EXISTS idx_topics_state ON topics(state);
-- 快照增量（?since=）按它找变过的话题，页面开着时每秒一次（T876）
CREATE INDEX IF NOT EXISTS idx_topics_touched ON topics(_updated_at);
-- 搜索按话题号找（T514、纯数字 514，数据约定 v68）
CREATE INDEX IF NOT EXISTS idx_topics_number ON topics(number);
ALTER TABLE topics ADD COLUMN IF NOT EXISTS ver bigint NOT NULL DEFAULT 0;
ALTER TABLE topics ADD COLUMN IF NOT EXISTS latest_summary jsonb;
CREATE INDEX IF NOT EXISTS idx_topics_latest_summary_null ON topics(key) WHERE latest_summary IS NULL;

CREATE TABLE IF NOT EXISTS turns (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  key varchar(160) NOT NULL UNIQUE,
  topic_key varchar(128) NOT NULL,
  seq integer NOT NULL DEFAULT 0,
  role varchar(16) NOT NULL DEFAULT 'agent',
  status varchar(16) NOT NULL DEFAULT 'done',
  body text NOT NULL DEFAULT '',
  rev varchar(64) NOT NULL DEFAULT '',
  ver bigint NOT NULL DEFAULT 0,
  data jsonb NOT NULL DEFAULT '{}'::jsonb,
  room_at double precision,
  _created_at TIMESTAMP(3) WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
  _created_by user_profile DEFAULT (CASE WHEN current_setting('app.user_id', TRUE) = '' THEN NULL ELSE concat('(', current_setting('app.user_id', TRUE), ')')::user_profile END),
  _updated_at TIMESTAMP(3) WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
  _updated_by user_profile DEFAULT (CASE WHEN current_setting('app.user_id', TRUE) = '' THEN NULL ELSE concat('(', current_setting('app.user_id', TRUE), ')')::user_profile END)
);
COMMENT ON TABLE turns IS 'Covey 推来的每一轮（你说的和它答的）';
CREATE INDEX IF NOT EXISTS idx_turns_topic_key ON turns(topic_key);
CREATE INDEX IF NOT EXISTS idx_turns_touched ON turns(_updated_at);
-- 话题的最近几轮、快照里每个话题的最新一轮（order by seq desc limit n）；现网库早就有，这里补上免得新建、重建的库丢了它（T1082）
CREATE INDEX IF NOT EXISTS idx_turns_topic_seq ON turns(topic_key, seq DESC);
-- 大厅里发到私聊的话题结论：只收 relayed_at 是数的那些行（几百行），按它倒序；查询条件写成一样的才用得上（T1082）
CREATE INDEX IF NOT EXISTS idx_turns_relayed ON turns(((data->>'relayed_at')::double precision) DESC) WHERE jsonb_typeof(data->'relayed_at') = 'number';
-- 看板「最近交付」按结束时刻倒序查近 24 小时已结束轮次，避免每次整表解压 turns.data
CREATE INDEX IF NOT EXISTS idx_turns_ended_at ON turns(((data->>'ended_at')::double precision) DESC) WHERE jsonb_typeof(data->'ended_at') = 'number';
-- 分房查询与统一时间线排序索引（数据约定 v83）
CREATE INDEX IF NOT EXISTS idx_turns_feed_scopes ON turns USING GIN ((data->'feed_scopes')) WHERE jsonb_typeof(data->'feed_scopes') = 'array';
CREATE INDEX IF NOT EXISTS idx_turns_room_at ON turns(((data->>'room_at')::double precision) DESC) WHERE jsonb_typeof(data->'room_at') = 'number';
ALTER TABLE turns ADD COLUMN IF NOT EXISTS ver bigint NOT NULL DEFAULT 0;
ALTER TABLE turns ADD COLUMN IF NOT EXISTS room_at double precision;
CREATE INDEX IF NOT EXISTS idx_turns_room_at_col ON turns(room_at DESC) WHERE room_at IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_turns_room_at_null ON turns(key) WHERE room_at IS NULL;

CREATE TABLE IF NOT EXISTS questions (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  key varchar(160) NOT NULL UNIQUE,
  topic_key varchar(128) NOT NULL,
  turn_key varchar(160),
  state varchar(16) NOT NULL DEFAULT 'open',
  rev varchar(64) NOT NULL DEFAULT '',
  ver bigint NOT NULL DEFAULT 0,
  data jsonb NOT NULL DEFAULT '{}'::jsonb,
  _created_at TIMESTAMP(3) WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
  _created_by user_profile DEFAULT (CASE WHEN current_setting('app.user_id', TRUE) = '' THEN NULL ELSE concat('(', current_setting('app.user_id', TRUE), ')')::user_profile END),
  _updated_at TIMESTAMP(3) WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
  _updated_by user_profile DEFAULT (CASE WHEN current_setting('app.user_id', TRUE) = '' THEN NULL ELSE concat('(', current_setting('app.user_id', TRUE), ')')::user_profile END)
);
COMMENT ON TABLE questions IS 'Covey 推来的等你回答的问题';
CREATE INDEX IF NOT EXISTS idx_questions_topic_key ON questions(topic_key);
CREATE INDEX IF NOT EXISTS idx_questions_state ON questions(state);
CREATE INDEX IF NOT EXISTS idx_questions_topic_created ON questions(topic_key, _created_at DESC);
ALTER TABLE questions ADD COLUMN IF NOT EXISTS ver bigint NOT NULL DEFAULT 0;

CREATE TABLE IF NOT EXISTS outbox (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  seq bigserial,
  op_id varchar(64) NOT NULL UNIQUE,
  kind varchar(16) NOT NULL,
  topic_key varchar(128),
  project_key varchar(128),
  payload jsonb NOT NULL DEFAULT '{}'::jsonb,
  state varchar(16) NOT NULL DEFAULT 'new',
  message text NOT NULL DEFAULT '',
  acked_at TIMESTAMP(3) WITH TIME ZONE,
  _created_at TIMESTAMP(3) WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
  _created_by user_profile DEFAULT (CASE WHEN current_setting('app.user_id', TRUE) = '' THEN NULL ELSE concat('(', current_setting('app.user_id', TRUE), ')')::user_profile END),
  _updated_at TIMESTAMP(3) WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
  _updated_by user_profile DEFAULT (CASE WHEN current_setting('app.user_id', TRUE) = '' THEN NULL ELSE concat('(', current_setting('app.user_id', TRUE), ')')::user_profile END)
);
COMMENT ON TABLE outbox IS '网页发出的操作（说一句、答题、停止……），Covey 取走执行后回执';
CREATE INDEX IF NOT EXISTS idx_outbox_seq ON outbox(seq);
CREATE INDEX IF NOT EXISTS idx_outbox_state ON outbox(state);
CREATE INDEX IF NOT EXISTS idx_outbox_topic_key ON outbox(topic_key);
CREATE INDEX IF NOT EXISTS idx_outbox_topic_seq ON outbox(topic_key, seq DESC) WHERE topic_key IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_outbox_steps_data ON outbox(acked_at) WHERE kind = 'steps_fetch' AND payload->'_data' IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_outbox_steps_lookup ON outbox(topic_key, (payload->>'job_id'), seq DESC) WHERE kind = 'steps_fetch';

CREATE TABLE IF NOT EXISTS sync_state (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  name varchar(64) NOT NULL UNIQUE,
  value jsonb NOT NULL DEFAULT '{}'::jsonb,
  _created_at TIMESTAMP(3) WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
  _created_by user_profile DEFAULT (CASE WHEN current_setting('app.user_id', TRUE) = '' THEN NULL ELSE concat('(', current_setting('app.user_id', TRUE), ')')::user_profile END),
  _updated_at TIMESTAMP(3) WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
  _updated_by user_profile DEFAULT (CASE WHEN current_setting('app.user_id', TRUE) = '' THEN NULL ELSE concat('(', current_setting('app.user_id', TRUE), ')')::user_profile END)
);
COMMENT ON TABLE sync_state IS '同步时间、设置页、用量等整块数据';

CREATE TABLE IF NOT EXISTS images (
  id varchar(64) PRIMARY KEY,
  mime varchar(32) NOT NULL,
  w integer NOT NULL DEFAULT 0,
  h integer NOT NULL DEFAULT 0,
  thumb_data bytea,
  full_data bytea,
  thumb_path text,
  full_path text,
  expires_at TIMESTAMP(3) WITH TIME ZONE NOT NULL,
  _created_at TIMESTAMP(3) WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
  _created_by user_profile DEFAULT (CASE WHEN current_setting('app.user_id', TRUE) = '' THEN NULL ELSE concat('(', current_setting('app.user_id', TRUE), ')')::user_profile END),
  _updated_at TIMESTAMP(3) WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
  _updated_by user_profile DEFAULT (CASE WHEN current_setting('app.user_id', TRUE) = '' THEN NULL ELSE concat('(', current_setting('app.user_id', TRUE), ')')::user_profile END)
);
COMMENT ON TABLE images IS 'Covey 推来的图片（一轮的缩略图和大图），消息之后 90 天过期；字节在妙搭文件存储（*_path），存不了时在 *_data';
CREATE INDEX IF NOT EXISTS idx_images_expires ON images(expires_at);
-- 2026-11-27 T876 之前建的库没有路径列：重套 schema.sql 时补上（见 migrations/20261127-t876-blobs.sql）
ALTER TABLE images ADD COLUMN IF NOT EXISTS thumb_path text;
ALTER TABLE images ADD COLUMN IF NOT EXISTS full_path text;

CREATE TABLE IF NOT EXISTS uploads (
  id varchar(32) PRIMARY KEY,
  name varchar(255) NOT NULL,
  mime varchar(128) NOT NULL,
  size bigint NOT NULL,
  parts integer NOT NULL,
  done boolean NOT NULL DEFAULT false,
  expires_at TIMESTAMP(3) WITH TIME ZONE NOT NULL,
  _created_at TIMESTAMP(3) WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
  _created_by user_profile DEFAULT (CASE WHEN current_setting('app.user_id', TRUE) = '' THEN NULL ELSE concat('(', current_setting('app.user_id', TRUE), ')')::user_profile END),
  _updated_at TIMESTAMP(3) WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
  _updated_by user_profile DEFAULT (CASE WHEN current_setting('app.user_id', TRUE) = '' THEN NULL ELSE concat('(', current_setting('app.user_id', TRUE), ')')::user_profile END)
);
COMMENT ON TABLE uploads IS '网页输入框传的附件（每个文件一行），传完 7 天后过期';
CREATE INDEX IF NOT EXISTS idx_uploads_expires ON uploads(expires_at);

CREATE TABLE IF NOT EXISTS upload_parts (
  upload_id varchar(32) NOT NULL REFERENCES uploads(id) ON DELETE CASCADE,
  n integer NOT NULL,
  data bytea,
  path text,
  bytes integer,
  _created_at TIMESTAMP(3) WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
  _created_by user_profile DEFAULT (CASE WHEN current_setting('app.user_id', TRUE) = '' THEN NULL ELSE concat('(', current_setting('app.user_id', TRUE), ')')::user_profile END),
  _updated_at TIMESTAMP(3) WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
  _updated_by user_profile DEFAULT (CASE WHEN current_setting('app.user_id', TRUE) = '' THEN NULL ELSE concat('(', current_setting('app.user_id', TRUE), ')')::user_profile END),
  PRIMARY KEY (upload_id, n)
);
COMMENT ON TABLE upload_parts IS '附件的分段（每段原始字节不超过 start 回的 part_bytes）；字节在妙搭文件存储（path），存不了时在 data';
ALTER TABLE upload_parts ADD COLUMN IF NOT EXISTS path text;
ALTER TABLE upload_parts ADD COLUMN IF NOT EXISTS bytes integer;
ALTER TABLE upload_parts ALTER COLUMN data DROP NOT NULL;

CREATE TABLE IF NOT EXISTS collabs (
  key varchar(128) PRIMARY KEY,
  integrator varchar(128) NOT NULL DEFAULT '',
  state varchar(24) NOT NULL DEFAULT 'open',
  rev text NOT NULL DEFAULT '',
  ver bigint NOT NULL DEFAULT 0,
  data jsonb NOT NULL DEFAULT '{}'::jsonb,
  updated_at double precision NOT NULL DEFAULT 0,
  _created_at TIMESTAMP(3) WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
  _created_by user_profile DEFAULT (CASE WHEN current_setting('app.user_id', TRUE) = '' THEN NULL ELSE concat('(', current_setting('app.user_id', TRUE), ')')::user_profile END),
  _updated_at TIMESTAMP(3) WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
  _updated_by user_profile DEFAULT (CASE WHEN current_setting('app.user_id', TRUE) = '' THEN NULL ELSE concat('(', current_setting('app.user_id', TRUE), ')')::user_profile END)
);
COMMENT ON TABLE collabs IS 'Covey 推来的协作（一次多参与者的往返：汇总方、协助方、每次咨询和答复）';
CREATE INDEX IF NOT EXISTS idx_collabs_integrator ON collabs(integrator);
CREATE INDEX IF NOT EXISTS idx_collabs_updated ON collabs(updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_collabs_touched ON collabs(_updated_at);
ALTER TABLE collabs ADD COLUMN IF NOT EXISTS ver bigint NOT NULL DEFAULT 0;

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
COMMENT ON TABLE sync_tombstones IS '轻量删除墓碑：记录近期被删的话题、专项、轮次与问题，供快照与轮次增量把删除传给浏览器';
CREATE INDEX IF NOT EXISTS idx_sync_tombstones_deleted_at ON sync_tombstones(deleted_at);
CREATE INDEX IF NOT EXISTS idx_sync_tombstones_topic ON sync_tombstones(topic_key, deleted_at) WHERE topic_key IS NOT NULL;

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

ALTER TABLE projects ENABLE ROW LEVEL SECURITY;
ALTER TABLE topics ENABLE ROW LEVEL SECURITY;
ALTER TABLE turns ENABLE ROW LEVEL SECURITY;
ALTER TABLE questions ENABLE ROW LEVEL SECURITY;
ALTER TABLE outbox ENABLE ROW LEVEL SECURITY;
ALTER TABLE sync_state ENABLE ROW LEVEL SECURITY;
ALTER TABLE images ENABLE ROW LEVEL SECURITY;
ALTER TABLE uploads ENABLE ROW LEVEL SECURITY;
ALTER TABLE upload_parts ENABLE ROW LEVEL SECURITY;
ALTER TABLE collabs ENABLE ROW LEVEL SECURITY;
ALTER TABLE sync_tombstones ENABLE ROW LEVEL SECURITY;
ALTER TABLE room_read_state ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS service_role_bypass_policy ON projects;
DROP POLICY IF EXISTS service_role_bypass_policy ON topics;
DROP POLICY IF EXISTS service_role_bypass_policy ON turns;
DROP POLICY IF EXISTS service_role_bypass_policy ON questions;
DROP POLICY IF EXISTS service_role_bypass_policy ON outbox;
DROP POLICY IF EXISTS service_role_bypass_policy ON sync_state;
DROP POLICY IF EXISTS service_role_bypass_policy ON images;
DROP POLICY IF EXISTS service_role_bypass_policy ON uploads;
DROP POLICY IF EXISTS service_role_bypass_policy ON upload_parts;
DROP POLICY IF EXISTS service_role_bypass_policy ON collabs;
DROP POLICY IF EXISTS service_role_bypass_policy ON sync_tombstones;
DROP POLICY IF EXISTS service_role_bypass_policy ON room_read_state;
CREATE POLICY service_role_bypass_policy ON projects TO service_role USING (true);
CREATE POLICY service_role_bypass_policy ON topics TO service_role USING (true);
CREATE POLICY service_role_bypass_policy ON turns TO service_role USING (true);
CREATE POLICY service_role_bypass_policy ON questions TO service_role USING (true);
CREATE POLICY service_role_bypass_policy ON outbox TO service_role USING (true);
CREATE POLICY service_role_bypass_policy ON sync_state TO service_role USING (true);
CREATE POLICY service_role_bypass_policy ON images TO service_role USING (true);
CREATE POLICY service_role_bypass_policy ON uploads TO service_role USING (true);
CREATE POLICY service_role_bypass_policy ON upload_parts TO service_role USING (true);
CREATE POLICY service_role_bypass_policy ON collabs TO service_role USING (true);
CREATE POLICY service_role_bypass_policy ON sync_tombstones TO service_role USING (true);
CREATE POLICY service_role_bypass_policy ON room_read_state TO service_role USING (true);

DROP POLICY IF EXISTS "只有主人能看" ON projects;
DROP POLICY IF EXISTS "只有主人能看" ON topics;
DROP POLICY IF EXISTS "只有主人能看" ON turns;
DROP POLICY IF EXISTS "只有主人能看" ON questions;
DROP POLICY IF EXISTS "只有主人能看" ON sync_state;
DROP POLICY IF EXISTS "只有主人能看" ON images;
DROP POLICY IF EXISTS "只有主人能看" ON collabs;
DROP POLICY IF EXISTS "只有主人能看" ON sync_tombstones;
DROP POLICY IF EXISTS "只有主人能读写" ON outbox;
DROP POLICY IF EXISTS "只有主人能读写" ON uploads;
DROP POLICY IF EXISTS "只有主人能读写" ON upload_parts;
DROP POLICY IF EXISTS "只有主人能读写" ON room_read_state;
CREATE POLICY "只有主人能看" ON projects AS PERMISSIVE FOR SELECT TO authenticated USING (current_setting('app.user_id', TRUE) = '<OWNER_UID>');
CREATE POLICY "只有主人能看" ON topics AS PERMISSIVE FOR SELECT TO authenticated USING (current_setting('app.user_id', TRUE) = '<OWNER_UID>');
CREATE POLICY "只有主人能看" ON turns AS PERMISSIVE FOR SELECT TO authenticated USING (current_setting('app.user_id', TRUE) = '<OWNER_UID>');
CREATE POLICY "只有主人能看" ON questions AS PERMISSIVE FOR SELECT TO authenticated USING (current_setting('app.user_id', TRUE) = '<OWNER_UID>');
CREATE POLICY "只有主人能看" ON sync_state AS PERMISSIVE FOR SELECT TO authenticated USING (current_setting('app.user_id', TRUE) = '<OWNER_UID>');
CREATE POLICY "只有主人能看" ON images AS PERMISSIVE FOR SELECT TO authenticated USING (current_setting('app.user_id', TRUE) = '<OWNER_UID>');
CREATE POLICY "只有主人能看" ON collabs AS PERMISSIVE FOR SELECT TO authenticated USING (current_setting('app.user_id', TRUE) = '<OWNER_UID>');
CREATE POLICY "只有主人能看" ON sync_tombstones AS PERMISSIVE FOR SELECT TO authenticated USING (current_setting('app.user_id', TRUE) = '<OWNER_UID>');
CREATE POLICY "只有主人能读写" ON outbox AS PERMISSIVE FOR ALL TO authenticated
  USING (current_setting('app.user_id', TRUE) = '<OWNER_UID>') WITH CHECK (current_setting('app.user_id', TRUE) = '<OWNER_UID>');
CREATE POLICY "只有主人能读写" ON uploads AS PERMISSIVE FOR ALL TO authenticated
  USING (current_setting('app.user_id', TRUE) = '<OWNER_UID>') WITH CHECK (current_setting('app.user_id', TRUE) = '<OWNER_UID>');
CREATE POLICY "只有主人能读写" ON upload_parts AS PERMISSIVE FOR ALL TO authenticated
  USING (current_setting('app.user_id', TRUE) = '<OWNER_UID>') WITH CHECK (current_setting('app.user_id', TRUE) = '<OWNER_UID>');
CREATE POLICY "只有主人能读写" ON room_read_state AS PERMISSIVE FOR ALL TO authenticated USING (current_setting('app.user_id', TRUE) = '<OWNER_UID>') WITH CHECK (current_setting('app.user_id', TRUE) = '<OWNER_UID>');

COMMIT;
