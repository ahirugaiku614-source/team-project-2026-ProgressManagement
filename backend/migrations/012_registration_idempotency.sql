
-- 012_registration_idempotency.sql
--
-- チーム・プロジェクト登録時の重複作成防止
-- 新規DB・既存DBの両方に対応する。
-- 運用者が対象DBを確認したうえで明示的に実行する。
-- アプリケーション起動時には自動適用しない。

BEGIN;

-- ========================================
-- 1. 必要なカラムの追加
-- ========================================

ALTER TABLE teams
ADD COLUMN IF NOT EXISTS created_by
INTEGER REFERENCES users(id);

ALTER TABLE teams
ADD COLUMN IF NOT EXISTS request_key VARCHAR(36);

ALTER TABLE projects
ADD COLUMN IF NOT EXISTS request_key VARCHAR(36);

-- ========================================
-- 2. カラム定義の検証
-- ========================================

DO $$
BEGIN
    IF EXISTS (
        SELECT 1
        FROM (
            VALUES
                ('teams', 'created_by', 'integer'),
                ('teams', 'request_key', 'character varying(36)'),
                ('projects', 'request_key', 'character varying(36)')
        ) AS expected(table_name, column_name, type_name)
        LEFT JOIN pg_attribute a
            ON a.attrelid = to_regclass(expected.table_name)
            AND a.attname = expected.column_name
            AND a.attnum > 0
            AND NOT a.attisdropped
        WHERE a.attname IS NULL
           OR format_type(a.atttypid, a.atttypmod)
                <> expected.type_name
           OR a.attnotnull
    ) THEN
        RAISE EXCEPTION
            'Unexpected registration column definition; operator inspection required';
    END IF;
END $$;

-- ========================================
-- 3. 外部キーの検証
-- ========================================

DO $$
BEGIN
    IF EXISTS (
        SELECT 1
        FROM (
            VALUES ('teams'), ('projects')
        ) AS expected(table_name)
        WHERE NOT EXISTS (
            SELECT 1
            FROM pg_constraint c
            JOIN pg_attribute a
                ON a.attrelid = c.conrelid
                AND a.attname = 'created_by'
            JOIN pg_attribute u
                ON u.attrelid = c.confrelid
                AND u.attname = 'id'
            WHERE c.conrelid = to_regclass(expected.table_name)
              AND c.contype = 'f'
              AND c.confrelid = 'users'::regclass
              AND c.conkey = ARRAY[a.attnum]
              AND c.confkey = ARRAY[u.attnum]
              AND c.convalidated
              AND NOT c.condeferrable
              AND c.confdeltype = 'a'
              AND c.confupdtype = 'a'
        )
    ) THEN
        RAISE EXCEPTION
            'Unexpected registration foreign key; operator inspection required';
    END IF;
END $$;

-- ========================================
-- 4. 重複作成防止インデックス
-- ========================================

CREATE UNIQUE INDEX IF NOT EXISTS
    uq_team_registration_key
ON teams (created_by, request_key);

CREATE UNIQUE INDEX IF NOT EXISTS
    uq_project_registration_key
ON projects (team_id, created_by, request_key);

-- ========================================
-- 5. インデックス定義の検証
-- ========================================

DO $$
BEGIN
    IF EXISTS (
        SELECT 1
        FROM (
            VALUES
                (
                    'teams',
                    'uq_team_registration_key',
                    ARRAY['created_by', 'request_key']::text[]
                ),
                (
                    'projects',
                    'uq_project_registration_key',
                    ARRAY['team_id', 'created_by', 'request_key']::text[]
                )
        ) AS expected(table_name, index_name, column_names)
        WHERE NOT EXISTS (
            SELECT 1
            FROM pg_index i
            JOIN pg_class idx
                ON idx.oid = i.indexrelid
            JOIN pg_am am
                ON am.oid = idx.relam
            WHERE i.indexrelid = to_regclass(expected.index_name)
              AND i.indrelid = to_regclass(expected.table_name)
              AND i.indisunique
              AND i.indisvalid
              AND i.indisready
              AND i.indimmediate
              AND i.indpred IS NULL
              AND i.indexprs IS NULL
              AND am.amname = 'btree'
              AND i.indnkeyatts = cardinality(expected.column_names)
              AND i.indnatts = cardinality(expected.column_names)
              AND (
                  SELECT array_agg(
                      a.attname::text ORDER BY k.position
                  )
                  FROM unnest(i.indkey)
                      WITH ORDINALITY AS k(attnum, position)
                  JOIN pg_attribute a
                      ON a.attrelid = i.indrelid
                      AND a.attnum = k.attnum
              ) = expected.column_names
        )
    ) THEN
        RAISE EXCEPTION
            'Unexpected registration unique index; operator inspection required';
    END IF;
END $$;

COMMIT;
