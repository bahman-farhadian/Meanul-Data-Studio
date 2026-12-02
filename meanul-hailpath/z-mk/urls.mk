.PHONY: urls
urls:
	@def=$$(ip route get 1.1.1.1 2>/dev/null | grep -oE 'dev [a-z0-9.-]+' | awk '{print $$2}' | head -1 || true); \
	ips=$$(ip -4 -o addr show scope global 2>/dev/null \
		| awk '{gsub(/\/.*/,"",$$4); print $$2, $$4}' \
		| grep -vE '^(docker[0-9]*|br-[0-9a-f]+|veth[0-9a-f]*) ' || true); \
	printf "\n  Interfaces for services with a network-facing host port:\n\n"; \
	if [ -z "$$ips" ]; then printf "    (none found — is this host on a network at all?)\n"; \
	else echo "$$ips" | while read -r ifc addr; do \
		mark=""; [ "$$ifc" = "$$def" ] && mark=" (default route)"; \
		printf "    %-16s %-16s%s\n" "$$addr" "$$ifc" "$$mark"; \
	done; fi; \
	printf "\n  Use an interface address for entries marked $(C)<host>$(X).\n\n"; \
	printf "  %-18s %s\n" "PostgreSQL"        "127.0.0.1:$(call getenv,PROXY_PG_PORT,5432)"; \
	printf "  %-18s %s\n" "Redis"             "<host>:$(call getenv,PROXY_REDIS_PORT,6379)"; \
	printf "  %-18s %s\n" "ksqlDB"            "http://<host>:$(call getenv,PROXY_KSQLDB_PORT,8089)"; \
	printf "  %-18s %s\n" "Debezium Connect"  "http://127.0.0.1:$(call getenv,PROXY_DEBEZIUM_PORT,8083)"; \
	printf "  %-18s %s\n" "ClickHouse HTTP"   "127.0.0.1:$(call getenv,PROXY_CH_HTTP_PORT,8123)"; \
	printf "  %-18s %s\n" "ClickHouse native" "127.0.0.1:$(call getenv,PROXY_CH_NATIVE_PORT,9000)"; \
	printf "  %-18s %s\n" "Grafana"           "http://<host>:$(call getenv,PROXY_GRAFANA_PORT,3000)"; \
	printf "  %-18s %s\n" "Tiles"             "http://<host>:$(call getenv,PROXY_TILES_PORT,8080)"; \
	printf "\n  A SQL client on this host uses the PostgreSQL and ClickHouse loopback ports.\n"; \
	printf "  Kafka is the one broker below. A client\n"; \
	printf "  is handed the address set by $(C)KAFKA_ADVERTISED_HOST$(X)\n"; \
	printf "  in $(ENV_FILE), not $(B)<host>$(X).\n\n"; \
	printf "  %-10s %s\n" "hailpath-kafka" "$(call getenv,KAFKA_ADVERTISED_HOST):9094"; \
	printf "\n"

