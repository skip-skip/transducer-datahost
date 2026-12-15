COMPOSE_FILES := -f docker-compose.yml -f docker-compose.geofig.yml
DC := docker compose $(COMPOSE_FILES)

.PHONY: complete

# Total rebuild: fresh git pull, then rebuild/recreate all Docker services
# including optional dependencies (geofig overlay).
complete:
	git pull --ff-only
	$(DC) pull db
	$(DC) build --pull --no-cache
	$(DC) up -d --force-recreate --remove-orphans
