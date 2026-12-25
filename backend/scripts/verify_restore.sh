#!/usr/bin/env bash
# Only restore a trusted archive in an ephemeral, network-isolated PostgreSQL container.
set -euo pipefail
[[ $# == 1 && -f "$1" && -s "$1" ]] || { echo 'Usage: bash verify_restore.sh trusted.dump' >&2; exit 2; }
command -v docker >/dev/null || { echo 'Docker required for isolated recovery' >&2; exit 2; }
[[ -z "${DOCKER_HOST:-}" || "$DOCKER_HOST" == unix://* ]] || exit 2
[[ $(docker context inspect --format '{{.Endpoints.docker.Host}}') == unix://* ]] || exit 2
container=$(docker run --pull=never --network none --rm -d --memory=2g --cpus=2 -e POSTGRES_HOST_AUTH_METHOD=trust -e POSTGRES_DB=rehearsal postgres:15)
trap 'docker stop -t 3 "$container" >/dev/null' EXIT
for i in {1..60}; do
  if docker exec "$container" pg_isready -h 127.0.0.1 -U postgres -d rehearsal >/dev/null; then break; fi
  sleep 1
done
docker exec "$container" pg_isready -h 127.0.0.1 -U postgres -d rehearsal >/dev/null
docker exec -i "$container" pg_restore --no-owner --no-privileges --exit-on-error --single-transaction -U postgres -d rehearsal < "$1"
docker exec "$container" psql -X -v ON_ERROR_STOP=1 -U postgres -d rehearsal -c 'SELECT version_num FROM alembic_version; SELECT count(*) AS application_count FROM system_applications;'
echo 'RESTORE_OK: isolated restore and metadata reads passed; reconcile counts before release.'
