# e-infra-clickhouse — this piece's own operational targets.
#
# Included by the root Makefile (`include e-infra-clickhouse/Makefile`), so
# every target here runs from the repository root, against the shared
# master .env — never `cd e-infra-clickhouse && make`. What this component
# is and how to verify it: README.md.

# =============================================================================
# ClickHouse
# =============================================================================

.PHONY: ch-ddl
ch-ddl:
	$(call say,ClickHouse tables)
	@$(COMPOSE) run --rm ch-ddl-init

.PHONY: ch-migrate
ch-migrate:
	$(call say,Retained ClickHouse warehouse)
	@running=$$($(COMPOSE) ps --status running --services hailpath-clickhouse-sink hailpath-bootstrap hailpath-archiver hailpath-grafana); \
	if [ -n "$$running" ]; then printf 'Stop these services before migrating:\n%s\n' "$$running" >&2; exit 1; fi
	@$(COMPOSE) run --rm ch-ddl-init --upgrade-v2

.PHONY: verify-ch
verify-ch:
	$(call say,ClickHouse)
	@$(COMPOSE) run --rm ch-ddl-init --verify
	$(call ok,ClickHouse catalog matches the expected tables and views)

.PHONY: ch-client
ch-client:
	@$(COMPOSE) exec hailpath-clickhouse clickhouse-client --user "$(call getenv,CH_USER)" --password "$(call getenv,CH_PASSWORD)" --database hailpath
