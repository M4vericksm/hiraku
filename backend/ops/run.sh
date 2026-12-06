#!/usr/bin/env bash
# Uma rodada da rotina: saude das fontes -> relatorio para a API -> reparo.
# Chamado pelo timer do systemd (ops/systemd/). Pode rodar a mao tambem.
set -euo pipefail

REPO="${HIRAKU_REPO:-$HOME/hiraku}"
BACKEND="$REPO/backend"
COMPOSE=(docker compose -f "$BACKEND/docker-compose.prod.yml")
OUT="$BACKEND/ops/data"
mkdir -p "$OUT"

echo "== $(date -Is) saude das fontes"
# Roda dentro da imagem da API e grava no volume dela (/app/data): a API le o
# relatorio de la e tira da busca agregada quem falhou. Codigo 1 = alguma
# fonte falhou, o que e esperado aqui.
"${COMPOSE[@]}" run --rm --no-deps -T api \
  python -m app.ops.health --json /app/data/health.json || true

rm -rf "$OUT/health.json" "$OUT/health.captures"
"${COMPOSE[@]}" cp api:/app/data/health.json "$OUT/health.json"
"${COMPOSE[@]}" cp api:/app/data/health.captures "$OUT/health.captures"

if [[ "${HIRAKU_REPAIR:-1}" == "0" ]]; then
  echo "reparo desligado (HIRAKU_REPAIR=0)"
  exit 0
fi

echo "== reparo"
docker build -q -f "$BACKEND/ops/Dockerfile.check" -t hiraku-check "$BACKEND" >/dev/null
# Rede propria da validacao (bridge com sub-rede fixa, para as regras do
# DOCKER-USER descritas no README poderem bloquear o host e a rede interna).
docker network inspect hiraku-check-net >/dev/null 2>&1   || docker network create --subnet 172.31.250.0/24 hiraku-check-net >/dev/null
"$BACKEND/ops/.venv/bin/python" "$BACKEND/ops/repair.py" \
  --health "$OUT/health.json" --repo "$REPO" ${HIRAKU_REPAIR_ARGS:-}
