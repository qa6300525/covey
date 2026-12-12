-- 网页工作台性能优化包 A：为 turns 补原生 room_at 列与索引消除未读全表扫描，为 topics 补 latest_summary 轻摘要列，
-- 并补齐 outbox / questions 复合索引。可重复执行（幂等），由 deploy.py 在单事务内执行。
BEGIN;

ALTER TABLE turns ADD COLUMN IF NOT EXISTS room_at double precision;
ALTER TABLE topics ADD COLUMN IF NOT EXISTS latest_summary jsonb;

UPDATE turns SET room_at = coalesce(
  case when jsonb_typeof(data->'room_at') = 'number' and (data->>'room_at')::double precision > 0
    then (data->>'room_at')::double precision end,
  case when jsonb_typeof(data->'relayed_at') = 'number' and (data->>'relayed_at')::double precision <> 0
    then (data->>'relayed_at')::double precision end,
  case when role = 'owner'
    then coalesce(case when jsonb_typeof(data->'started_at') = 'number' then (data->>'started_at')::double precision end,
      case when jsonb_typeof(data->'ended_at') = 'number' then (data->>'ended_at')::double precision end)
    else coalesce(nullif(case when jsonb_typeof(data->'ended_at') = 'number' then (data->>'ended_at')::double precision end, 0),
      nullif(case when jsonb_typeof(data->'started_at') = 'number' then (data->>'started_at')::double precision end, 0)) end,
  0)
WHERE room_at IS NULL;

CREATE INDEX IF NOT EXISTS idx_turns_room_at_col ON turns(room_at DESC) WHERE room_at IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_turns_room_at_null ON turns(key) WHERE room_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_topics_latest_summary_null ON topics(key) WHERE latest_summary IS NULL;
CREATE INDEX IF NOT EXISTS idx_outbox_topic_seq ON outbox(topic_key, seq DESC) WHERE topic_key IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_questions_topic_created ON questions(topic_key, _created_at DESC);

COMMIT;
