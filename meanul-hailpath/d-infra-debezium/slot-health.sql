SELECT json_build_object(
    'sampled_at', clock_timestamp(),
    'database', current_database(),
    'pg_wal_bytes', (SELECT coalesce(sum(size), 0) FROM pg_ls_waldir()),
    'max_slot_wal_keep_size', current_setting('max_slot_wal_keep_size'),
    'slot', (
        SELECT json_build_object(
            'name', slot_name, 'plugin', plugin, 'type', slot_type,
            'database', database, 'active', active, 'wal_status', wal_status,
            'inactive_since', inactive_since, 'invalidation_reason', invalidation_reason,
            'restart_lsn', restart_lsn, 'confirmed_flush_lsn', confirmed_flush_lsn,
            'retained_wal_bytes', pg_wal_lsn_diff(pg_current_wal_lsn(), restart_lsn),
            'unconfirmed_wal_bytes', pg_wal_lsn_diff(pg_current_wal_lsn(), confirmed_flush_lsn),
            'safe_wal_size', safe_wal_size
        )
        FROM pg_replication_slots WHERE slot_name = :'slot_name'
    )
);
