# d-infra-debezium — this piece's own operational targets.
#
# Included by the root Makefile (`include d-infra-debezium/Makefile`), so
# every target here runs from the repository root, against the shared
# master .env — never `cd d-infra-debezium && make`. What this component is
# and how to verify it: README.md.

# =============================================================================
# Debezium
# =============================================================================

.PHONY: avro-converter-prepare
avro-converter-prepare:
	$(call say,Debezium Avro converter)
	@bash d-infra-debezium/converter-prepare.sh "$(ENV_FILE)"

.PHONY: cdc-register
cdc-register: pg-allow-cdc
	$(call say,Debezium connector)
	@$(COMPOSE) run --rm connector-register

CDC_CACHE_TIMEOUT ?= 90
CDC_VERIFY_DB = $(call getenv,CDC_PG_DATABASE,$(call getenv,PG_DATABASE,hailpath))

.PHONY: verify-cdc
verify-cdc:
	$(call say,Debezium and Redis CDC)
	@python3 d-infra-debezium/verify-cdc.py --database "$(CDC_VERIFY_DB)" --cache-timeout "$(CDC_CACHE_TIMEOUT)"

.PHONY: cdc-wal
cdc-wal:
	@python3 d-infra-debezium/verify-cdc.py --database "$(CDC_VERIFY_DB)" --wal-only
