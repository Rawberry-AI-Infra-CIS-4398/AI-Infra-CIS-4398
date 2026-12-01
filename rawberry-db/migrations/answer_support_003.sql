BEGIN;

ALTER TABLE chat_turn
    ADD COLUMN IF NOT EXISTS answer_support JSONB
        CHECK (jsonb_typeof(answer_support) = 'object');

INSERT INTO schema_migration (version)
VALUES ('answer_support_003')
ON CONFLICT (version) DO NOTHING;

COMMIT;
