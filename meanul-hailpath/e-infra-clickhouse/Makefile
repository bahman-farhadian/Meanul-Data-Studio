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

.PHONY: verify-ch
verify-ch:
	$(call say,ClickHouse)
	@problems=$$($(COMPOSE) exec -T hailpath-clickhouse clickhouse-client \
		--user "$(call getenv,CH_USER)" --password "$(call getenv,CH_PASSWORD)" \
		--param_database=hailpath --param_allow_missing=0 < e-infra-clickhouse/catalog-check.sql); \
	if [ -n "$$problems" ]; then printf '%s\n' "$$problems" >&2; exit 1; fi
	$(call ok,ClickHouse catalog matches the expected tables and views)

.PHONY: ch-client
ch-client:
	@$(COMPOSE) exec hailpath-clickhouse clickhouse-client --user "$(call getenv,CH_USER)" --password "$(call getenv,CH_PASSWORD)" --database hailpath
