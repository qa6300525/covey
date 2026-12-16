-- 已有妙搭库在线零锁表补齐性能索引（T379）：
-- 注意：CREATE INDEX CONCURRENTLY 不能在 BEGIN/COMMIT 事务块中执行，请逐条在妙搭 DB 控制台或 psql 中执行。
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_projects_updated ON projects(updated_at DESC);
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_topics_updated ON topics(updated_at DESC);
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_topics_number ON topics(number);
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_topics_node_updated ON topics ((coalesce(data->>'node', '')), updated_at DESC);
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_topics_subagents_gin ON topics USING gin ((data->'subagents'));
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_turns_topic_seq ON turns(topic_key, seq);
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_turns_running ON turns(topic_key, seq DESC) WHERE status = 'running' AND role <> 'owner';
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_turns_updated_at ON turns(_updated_at);
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_turns_node_updated ON turns ((coalesce(data->>'node', '')), _updated_at DESC);
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_turns_ended_at ON turns (((data->>'ended_at')::double precision) DESC) WHERE role <> 'owner' AND status IN ('done', 'failed') AND jsonb_typeof(data->'ended_at') = 'number';
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_turns_relayed_at ON turns (((data->>'relayed_at')::double precision) DESC) WHERE jsonb_typeof(data->'relayed_at') = 'number';
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_turns_message_id ON turns ((data->>'message_id')) WHERE data->>'message_id' IS NOT NULL;
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_questions_updated_at ON questions(_updated_at);
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_outbox_state_seq ON outbox(state, seq);
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_outbox_topic_seq ON outbox(topic_key, seq DESC);
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_outbox_project_seq ON outbox(project_key, seq DESC);
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_outbox_kind_seq ON outbox(kind, seq DESC);
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_sync_state_name_pattern ON sync_state (name varchar_pattern_ops);
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_collabs_helpers_gin ON collabs USING gin ((data->'helpers'));
