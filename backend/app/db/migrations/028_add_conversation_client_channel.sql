-- Web/App 共用 source='web' 已无法区分历史会话来源；新增 client_channel 记录来源端。
-- App 端由 SessionMapper.new_session_id 生成，后缀为 12 位十六进制，Web 端为 9 位 base36 或
-- 后端 8 位 UUID 前缀，因此可据此回填历史 App 会话。
BEGIN;

ALTER TABLE IF EXISTS conversation_catalog
    ADD COLUMN IF NOT EXISTS client_channel VARCHAR(16) NOT NULL DEFAULT 'web';

UPDATE conversation_catalog
SET client_channel = 'app'
WHERE source = 'web'
  AND client_channel = 'web'
  AND session_id ~ '^[a-z_]+_session_[0-9]+_[0-9a-f]{12}$';

COMMIT;
