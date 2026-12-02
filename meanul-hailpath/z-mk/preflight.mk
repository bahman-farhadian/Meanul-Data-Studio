.PHONY: preflight
preflight:
	$(call say,Preflight)
	@fail=0; \
	command -v docker >/dev/null 2>&1 \
		&& printf "  $(G)ok$(X)      docker %s\n" "$$(docker version -f '{{.Server.Version}}' 2>/dev/null || echo '(daemon unreachable)')" \
		|| { printf "  $(R)FAIL$(X)    docker is not installed\n"; fail=1; }; \
	docker info >/dev/null 2>&1 \
		|| { printf "  $(R)FAIL$(X)    the Docker daemon is not reachable (are you root / in the docker group?)\n"; fail=1; }; \
	cv=$$($(COMPOSE) version --short 2>/dev/null || echo none); \
	case "$$cv" in none) printf "  $(R)FAIL$(X)    the compose plugin is missing\n"; fail=1;; \
		1.*) printf "  $(R)FAIL$(X)    compose $$cv is v1; this stack needs v2+ for include:\n"; fail=1;; \
		*)   printf "  $(G)ok$(X)      compose %s\n" "$$cv";; esac; \
	cores=$$(nproc); mem=$$(awk '/MemTotal/{printf "%d", $$2/1024/1024}' /proc/meminfo); \
	[ "$$cores" -ge 12 ] && printf "  $(G)ok$(X)      %s cores (budget assumes 12)\n" "$$cores" \
		|| printf "  $(Y)warn$(X)    %s cores; the budget assumes 12 — turn the pacing down\n" "$$cores"; \
	[ "$$mem" -ge 16 ] && printf "  $(G)ok$(X)      %s GB RAM (the stack resolves to ~12 GB steady state)\n" "$$mem" \
		|| printf "  $(Y)warn$(X)    %s GB RAM; the stack resolves to ~12 GB steady state and this host has no room for it\n" "$$mem"; \
	root=$$(docker info -f '{{.DockerRootDir}}' 2>/dev/null || echo /var/lib/docker); \
	avail=$$(df -BG --output=avail "$$root" 2>/dev/null | tail -1 | tr -dc '0-9'); \
	if [ -n "$$avail" ] && [ "$$avail" -ge 100 ]; then \
		printf "  $(G)ok$(X)      %s GB free on %s\n" "$$avail" "$$root"; \
	else \
		printf "  $(Y)warn$(X)    only %s GB free on %s — images are ~15 GB and ClickHouse grows ~1-2 GB/day.\n" "$$avail" "$$root"; \
		printf "              Move Docker's data-root to a big disk before deploying.\n"; \
	fi; \
	if [ ! -f $(ENV_FILE) ]; then \
		printf "  $(R)FAIL$(X)    no $(ENV_FILE) — run 'make init' first\n"; fail=1; \
	else \
		printf "  $(G)ok$(X)      $(ENV_FILE) present\n"; \
		left=$$(grep -cE '^[A-Z_]+=.*change-me' $(ENV_FILE) || true); \
		if [ "$$left" -gt 0 ]; then \
			printf "  $(R)FAIL$(X)    %s setting(s) still hold a change-me placeholder:\n" "$$left"; \
			grep -nE '^[A-Z_]+=.*change-me' $(ENV_FILE) | sed 's/=.*/=.../' | sed 's/^/              /'; \
			fail=1; \
		else printf "  $(G)ok$(X)      no change-me placeholders left\n"; fi; \
		missing=""; \
		for v in PG_SUPERUSER_PASSWORD REDIS_PASSWORD \
		         CH_PASSWORD CH_WRITER_PASSWORD CH_READER_PASSWORD GRAFANA_ADMIN_PASSWORD \
		         KAFKA_CLUSTER_ID KAFKA_SASL_PASSWORD KAFKA_SSL_STORE_PASSWORD \
		         KSQLDB_ADMIN_PASSWORD; do \
			grep -qE "^$$v=.+" $(ENV_FILE) || missing="$$missing $$v"; done; \
		[ -z "$$missing" ] && printf "  $(G)ok$(X)      every required setting has a value\n" \
			|| { printf "  $(R)FAIL$(X)    missing or empty:%s\n" "$$missing"; fail=1; }; \
		dupes=$$(grep -oE '^[A-Z_][A-Z0-9_]*=' $(ENV_FILE) | sort | uniq -d | tr -d '=' | tr '\n' ' ' || true); \
		[ -z "$$dupes" ] && printf "  $(G)ok$(X)      no setting is defined twice\n" \
			|| printf "  $(Y)warn$(X)    defined more than once (the last wins): %s\n" "$$dupes"; \
	fi; \
	root=$$(grep -E '^HAILPATH_VOLUME_ROOT=' $(ENV_FILE) 2>/dev/null | tail -1 | cut -d= -f2-); \
	if [ -z "$$root" ]; then printf "  $(R)FAIL$(X)    HAILPATH_VOLUME_ROOT is not set in $(ENV_FILE)\n"; fail=1; \
	elif [ ! -d "$$root" ]; then printf "  $(R)FAIL$(X)    HAILPATH_VOLUME_ROOT %s does not exist — run 'make init'\n" "$$root"; fail=1; \
	elif [ ! -w "$$root" ]; then printf "  $(R)FAIL$(X)    HAILPATH_VOLUME_ROOT %s is not writable\n" "$$root"; fail=1; \
	else \
		vfree=$$(df -BG --output=avail "$$root" 2>/dev/null | tail -1 | tr -dc '0-9'); \
		vdev=$$(df --output=source "$$root" 2>/dev/null | tail -1); \
		if [ -n "$$vfree" ] && [ "$$vfree" -ge 200 ]; then \
			printf "  $(G)ok$(X)      data volumes -> %s (%s GB free on %s)\n" "$$root" "$$vfree" "$$vdev"; \
		else \
			printf "  $(Y)warn$(X)    data volumes -> %s, only %s GB free — ClickHouse grows 1-2 GB/day\n" "$$root" "$$vfree"; \
		fi; \
	fi; \
	docker network inspect $(NETWORK) >/dev/null 2>&1 \
		&& printf "  $(G)ok$(X)      network $(NETWORK) exists\n" \
		|| { printf "  $(R)FAIL$(X)    network $(NETWORK) is missing — run 'make init'\n"; fail=1; }; \
	missing=""; n=0; \
	for d in $$($(COMPOSE) config 2>/dev/null | grep -oE 'device: .+' | cut -d' ' -f2- || true); do \
		n=$$((n+1)); [ -d "$$d" ] || missing="$$missing $$(basename "$$d")"; done; \
	if [ "$$n" -eq 0 ]; then :; \
	elif [ -z "$$missing" ]; then \
		printf "  $(G)ok$(X)      all %s volume directories exist\n" "$$n"; \
	else \
		printf "  $(R)FAIL$(X)    volume directories the stack mounts do not exist:\n"; \
		for m in $$missing; do printf "                %s\n" "$$m"; done; \
		printf "              Run $(C)make init$(X) — it creates exactly the paths the compose\n"; \
		printf "              model mounts. A container cannot start without its own.\n"; \
		fail=1; \
	fi; \
	missingimg=""; nimg=0; \
	for i in $$($(COMPOSE) --profile init config --images 2>/dev/null | sort -u || true); do \
		nimg=$$((nimg+1)); docker image inspect "$$i" >/dev/null 2>&1 || missingimg="$$missingimg $$i"; done; \
	graph=$$(grep -E '^HAILPATH_VOLUME_ROOT=' $(ENV_FILE) 2>/dev/null | tail -1 | cut -d= -f2-)/hailpath-lion-data/routable-graph.dump; \
	mbtiles=$$(grep -E '^HAILPATH_VOLUME_ROOT=' $(ENV_FILE) 2>/dev/null | tail -1 | cut -d= -f2-)/hailpath-tiles-data/lion.mbtiles; \
	tile_stamp="$${mbtiles%.mbtiles}.inputs.sha256"; \
	if [ -s "$$graph" ] && [ -r "$$graph" ] && [ -s "$$mbtiles" ]; then \
		inputs=$$(sha256sum "$$graph" f-infra-grafana/tiles/build-lion.sh | cut -d ' ' -f1); \
		if [ ! -f "$$tile_stamp" ] || [ "$$(cat "$$tile_stamp")" != "$$inputs" ]; then \
			printf "  $(R)FAIL$(X)    LION tiles are stale — run $(C)make tiles-prepare$(X)\n"; \
			fail=1; \
		fi; \
	fi; \
	gfplugin=$$(grep -E '^HAILPATH_VOLUME_ROOT=' $(ENV_FILE) 2>/dev/null | tail -1 | cut -d= -f2-)/hailpath-grafana-plugins/grafana-clickhouse-datasource; \
	avro=$$(grep -E '^HAILPATH_VOLUME_ROOT=' $(ENV_FILE) 2>/dev/null | tail -1 | cut -d= -f2-)/hailpath-connect-plugins/confluent-avro-converter; \
	if [ ! -d "$$gfplugin" ]; then \
		printf "  $(R)FAIL$(X)    Grafana ClickHouse plugin is missing — $(C)make grafana-plugin-prepare$(X)\n"; \
		fail=1; \
	fi; \
	if [ $$(find "$$avro" -name '*.jar' 2>/dev/null | wc -l) -eq 0 ]; then \
		printf "  $(R)FAIL$(X)    Avro converter jars are missing — $(C)make avro-converter-prepare$(X)\n"; \
		fail=1; \
	fi; \
	if [ "$$nimg" -gt 0 ] && [ -z "$$missingimg" ] && [ -s "$$graph" ] && [ -r "$$graph" ] && [ -s "$$mbtiles" ] && [ -d "$$gfplugin" ] && [ $$(find "$$avro" -name '*.jar' 2>/dev/null | wc -l) -gt 0 ]; then \
		printf "  $(G)ok$(X)      all %s images built; LION graph, tiles, plugin and converter are on disk\n" "$$nimg"; \
		printf "  $(G)ok$(X)      nothing left to do needs the internet\n"; \
	else \
		if [ -n "$$missingimg" ]; then \
			printf "  $(R)FAIL$(X)    %s image(s) not built or pulled yet:\n" "$$(echo $$missingimg | wc -w)"; \
			for m in $$missingimg; do printf "                %s\n" "$$m"; done; \
			printf "              Run $(C)make prepare$(X) — it pulls, builds and prepares the map.\n"; \
			printf "              That is the only step that needs the internet.\n"; \
			fail=1; \
		fi; \
		if [ ! -s "$$graph" ] || [ ! -r "$$graph" ]; then \
			printf "  $(R)FAIL$(X)    the routable graph is missing or unreadable — check the data path and run $(C)make lion-prepare$(X)\n"; \
			fail=1; \
		fi; \
		if [ ! -s "$$mbtiles" ]; then \
			printf "  $(R)FAIL$(X)    lion.mbtiles is missing — Grafana maps 503/404 until $(C)make tiles-prepare$(X)\n"; \
			printf "              Once. make destroy keeps hailpath-tiles-data; make nuke is what deletes it.\n"; \
			fail=1; \
		fi; \
		probe=$$(grep -E '^BUSYBOX_IMAGE=' $(ENV_FILE) 2>/dev/null | tail -1 | cut -d= -f2-); \
		probe=$${probe:-busybox:1.38.0}; \
		buildnet=$$(grep -E '^BUILD_NETWORK=' $(ENV_FILE) 2>/dev/null | tail -1 | cut -d= -f2-); \
		runnet=""; \
		[ "$$buildnet" = host ] && runnet="--network host"; \
		docker image inspect "$$probe" >/dev/null 2>&1 || docker pull -q "$$probe" >/dev/null 2>&1 || true; \
		if ! docker image inspect "$$probe" >/dev/null 2>&1; then \
		printf "  $(Y)warn$(X)    could not fetch %s, so container networking was not checked\n" "$$probe"; \
		elif docker run --rm $$runnet "$$probe" sh -c 'nslookup deb.debian.org >/dev/null 2>&1' >/dev/null 2>&1; then \
		if docker run --rm $$runnet "$$probe" sh -c 'wget -q -T5 -O- http://deb.debian.org/ >/dev/null 2>&1' >/dev/null 2>&1; then \
			if [ "$$buildnet" = host ]; then \
			printf "  $(G)ok$(X)      image builds use the host network and can reach the internet\n"; \
			else \
			printf "  $(G)ok$(X)      containers can resolve DNS and reach the internet\n"; \
			fi; \
			elif [ "$$buildnet" = host ]; then \
			printf "  $(Y)warn$(X)    the host network resolves names but cannot fetch packages.\n"; \
			printf "              Image builds install packages on that network. lion-fetch and\n"; \
			printf "              tiles-prepare run on the host, and bootstrap only restores what they built.\n"; \
			printf "                $(C)curl -sS -m10 -I http://deb.debian.org/ | head -1$(X)\n"; \
			else \
			printf "  $(R)FAIL$(X)    containers resolve DNS but cannot reach the internet.\n"; \
			printf "              Image pulls still work (the daemon fetches those over the host's\n"; \
			printf "              own stack), but every image built here installs packages, and that\n"; \
			printf "              runs inside a container.\n"; \
			printf "                $(C)curl -sS -m10 -I http://deb.debian.org/ | head -1$(X)\n"; \
			printf "                $(C)docker run --rm %s wget -O- -T8 http://deb.debian.org/$(X)\n" "$$probe"; \
			printf "              If the host can reach them and only the bridge cannot, set\n"; \
			printf "              $(C)BUILD_NETWORK=host$(X) in $(ENV_FILE). A tunnel does not carry\n"; \
			printf "              traffic forwarded from a container.\n"; \
			fail=1; \
			fi; \
		elif [ "$$buildnet" = host ]; then \
		printf "  $(R)FAIL$(X)    the host network cannot resolve DNS, so image builds cannot install packages.\n"; \
		printf "              A bridge container refused 8.8.8.8 is a different path. Builds use\n"; \
		printf "              the host network, and that is the one this check just tried.\n"; \
		printf "                $(C)docker run --rm --network host %s nslookup deb.debian.org$(X)\n" "$$probe"; \
		fail=1; \
		else \
		printf "  $(R)FAIL$(X)    containers cannot resolve DNS, so no image can be built.\n"; \
		printf "              Image pulls still work (the daemon uses the host's stack), so this\n"; \
		printf "              looks fine until the first build. Usual causes:\n"; \
		printf "                net.ipv4.ip_forward is 0   -> sysctl -w net.ipv4.ip_forward=1\n"; \
		printf "                iptables FORWARD drops     -> iptables -S FORWARD | head\n"; \
		printf "                no resolver in the container -> add \"dns\" to /etc/docker/daemon.json\n"; \
		printf "              A tunnel often refuses DNS from the bridge while the host still resolves.\n"; \
		printf "              Set $(C)BUILD_NETWORK=host$(X) when that is the case.\n"; \
		printf "                $(C)docker run --rm %s nslookup deb.debian.org$(X)\n" "$$probe"; \
		fail=1; \
		fi; \
	fi; \
	$(COMPOSE) config -q 2>/dev/null \
		&& printf "  $(G)ok$(X)      all 14 components resolve from $(ENV_FILE)\n" \
		|| { printf "  $(R)FAIL$(X)    the compose model does not resolve:\n"; $(COMPOSE) config -q 2>&1 | sed 's/^/              /'; fail=1; }; \
	if command -v ss >/dev/null 2>&1; then listening=$$(ss -ltn 2>/dev/null | awk 'NR>1{print $$4}' || true); \
	elif command -v netstat >/dev/null 2>&1; then listening=$$(netstat -ltn 2>/dev/null | awk 'NR>2{print $$4}' || true); \
	else listening=""; fi; \
	if [ -z "$$listening" ]; then \
		printf "  $(Y)warn$(X)    no ss or netstat here, so host ports were not checked\n"; \
	else \
		ours=$$(docker ps --filter "label=com.docker.compose.project=meanul-hailpath" \
			--format '{{.Ports}}' 2>/dev/null | grep -oE '[0-9]+->' | tr -d '>-' | sort -u || true); \
		busy=""; mine=""; \
		for p in $$(grep -oE '^PROXY_[A-Z_]+PORT=[0-9]+' $(ENV_FILE) 2>/dev/null | cut -d= -f2); do \
			echo "$$listening" | grep -qE "[:.]$$p\$$" || continue; \
			if echo "$$ours" | grep -qx "$$p"; then mine="$$mine $$p"; else busy="$$busy $$p"; fi; done; \
		if [ -n "$$busy" ]; then \
			printf "  $(R)FAIL$(X)    host ports held by something else:%s\n" "$$busy"; fail=1; \
			for p in $$busy; do \
				who=$$(ss -ltnp 2>/dev/null | grep -E "[:.]$$p[[:space:]]" \
					| grep -oE 'users:\(\("[^"]+"' | grep -oE '"[^"]+"' | tr -d '"' | sort -u | paste -sd, - || true); \
				ctr=$$(docker ps --format '{{.Names}}\t{{.Ports}}' 2>/dev/null | grep -E "[:.]$$p->" | cut -f1 | paste -sd, - || true); \
				if [ -n "$$ctr" ]; then label="container $$ctr"; \
				elif [ -n "$$who" ]; then label="host process $$who"; \
				else label="something this user cannot see — retry: sudo ss -ltnp | grep :$$p"; fi; \
				printf "            %-6s held by %s\n" "$$p" "$$label"; \
			done; \
			printf "            Either stop that, or change the PROXY_* port in $(ENV_FILE).\n"; \
		elif [ -n "$$mine" ]; then \
			printf "  $(G)ok$(X)      published ports are held by this stack's own containers (already up)\n"; \
		else \
			printf "  $(G)ok$(X)      every published host port is free\n"; \
		fi; \
	fi; \
	echo; \
	if [ "$$fail" -ne 0 ]; then printf "$(R)$(B)preflight failed — fix the above before deploying.$(X)\n\n"; exit 1; \
	else printf "$(G)$(B)preflight passed.$(X)\n\n"; fi


# Both init and up call this. After make destroy the tree is gone, and
# requiring a manual make init in between would be a trap: the error would
# arrive from preflight, several steps away from the cause.
#
# --profile init, because compose config omits a volume no active-profile
# service mounts - and hailpath-lion-data is mounted only by graph-restore,
# which is init-profiled. Without it that one directory never gets made
# here, and a local bind volume whose device does not exist fails the mount
# rather than creating it.
.PHONY: _mk-data-tree
_mk-data-tree:
	@root=$$(grep -E '^HAILPATH_VOLUME_ROOT=' $(ENV_FILE) 2>/dev/null | tail -1 | cut -d= -f2-); \
	[ -n "$$root" ] || exit 0; \
	for d in $$($(COMPOSE) --profile init config 2>/dev/null | grep -oE 'device: .+' | cut -d' ' -f2- || true); do \
		mkdir -p "$$d"; done; \
	made=$$(find "$$root" -maxdepth 1 -mindepth 1 -type d -name 'hailpath-*' 2>/dev/null | wc -l); \
	free=$$(df -BG --output=avail "$$root" 2>/dev/null | tail -1 | tr -dc '0-9'); \
	printf "  $(G)ok$(X)      %s data directories under %s (%s GB free)\n" "$$made" "$$root" "$$free"

