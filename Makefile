# Deploy/ops entry points. Never `docker compose down/stop` this service (see AGENTS.md).
.PHONY: deploy restart stop-job status test lint

KIND ?= curate

deploy:            ## build, guard against running jobs, recreate in place, verify (rollback on failure)
	./scripts/deploy.sh

restart:           ## code-only changes (bind mount): guard, `docker compose restart`, verify
	./scripts/restart.sh

stop-job:          ## cancel the running job: make stop-job KIND=curate|research|reconcile
	docker compose exec -T video-summarizer /usr/bin/curl -sS -X DELETE http://localhost:8101/api/jobs/$(KIND); echo

status:            ## container, image git.rev label, host HEAD, one line per job (read-only)
	./scripts/status.sh

test:
	uv run pytest -q

lint:
	uv run pre-commit run -a
