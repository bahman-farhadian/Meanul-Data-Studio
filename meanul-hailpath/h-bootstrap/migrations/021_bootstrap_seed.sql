CREATE TABLE IF NOT EXISTS bootstrap_seed (
    singleton        boolean PRIMARY KEY CHECK (singleton),
    anchor_at        timestamptz NOT NULL,
    warehouse_uuid   uuid NOT NULL,
    settings         jsonb NOT NULL,
    manifest         jsonb,
    verified         jsonb NOT NULL DEFAULT '{}'::jsonb,
    ready_at         timestamptz
);
