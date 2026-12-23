# Rotina de saúde e reparo das fontes

Roda na VM, a cada 6 horas, em três etapas:

1. **Saúde** (`python -m app.ops.health`, dentro da imagem da API). Para cada
   fonte, faz busca → obra → capítulos → páginas → primeira imagem, mede o
   tempo e classifica a falha:
   - `blocked`: 401, 403 ou 429, ou 503 com página de desafio anti-bot;
   - `down`: DNS ou conexão falhando, 5xx;
   - `broken`: o site responde, mas o adapter não entende mais a resposta.
2. **Fallback na API**: o relatório fica em `/app/data/health.json`
   (`HIRAKU_HEALTH_FILE`). A busca agregada pula as fontes que falharam e as
   devolve sozinha quando uma rodada seguinte passar. Busca, obra e capítulos
   de uma fonte específica continuam liberados. Relatório com mais de 36 h é
   ignorado, para a rotina parada não tirar fontes do ar para sempre.
3. **Reparo** (`ops/repair.py`, no host):
   - `blocked` e `down` → abre uma issue recomendando remover a fonte (o
     projeto não contorna anti-bot);
   - `broken` → manda ao Claude o código do adapter, o erro e as respostas HTTP
     capturadas. A correção é validada num container descartável, sem segredos
     (`pytest` + saúde só daquela fonte). Passou → branch `fix/fonte-…` + PR para
     você revisar. Não passou → relatório em `ops/reports/`. **Nunca faz merge.**

## Custo

Só chama a API quando uma fonte está `broken`, no máximo `--max` fontes por
rodada (padrão 2), e a mesma falha não é reenviada antes de 7 dias
(`ops/state.json`). Cada tentativa manda cerca de 35 mil tokens (adapter +
respostas do site). O modelo padrão é `claude-opus-5-5` (troque com
`HIRAKU_REPAIR_MODEL`).

## Instalação na VM

Pré-requisitos: o checkout em `~/hiraku` (o mesmo de onde sobe o
`docker-compose.prod.yml`), Docker, `git`, `gh` e Python 3.11+ com `venv`.

```bash
cd ~/hiraku && git pull
cd backend

# 1. Ambiente do reparo (fora do container)
python3 -m venv ops/.venv
ops/.venv/bin/pip install -r ops/requirements.txt

# 2. Segredos
cp ops/.env.example ops/.env && chmod 600 ops/.env
nano ops/.env        # ANTHROPIC_API_KEY e GH_TOKEN

# 3. Sobe a API com o HIRAKU_HEALTH_FILE novo
docker compose -f docker-compose.prod.yml up -d --build

# 4. Primeira rodada à mão, sem abrir PR
HIRAKU_REPAIR_ARGS=--dry-run ops/run.sh

# 5. Agenda (troque SEU_USUARIO no .service antes)
sed -i "s/SEU_USUARIO/$USER/g" ops/systemd/hiraku-health.service
sudo cp ops/systemd/hiraku-health.* /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now hiraku-health.timer
```

### Isolar a validação (recomendado)

A correção proposta é código executado na sua VM. Os testes rodam com
`--network none`; só a checagem da fonte sai para a internet, pela rede
`hiraku-check-net` (172.31.250.0/24, criada pelo `run.sh`). Impeça essa rede de
alcançar o host, a rede interna e o serviço de metadados:

```bash
for net in 10.0.0.0/8 172.16.0.0/12 192.168.0.0/16 169.254.0.0/16 127.0.0.0/8; do
  sudo iptables -I DOCKER-USER -s 172.31.250.0/24 -d "$net" -j DROP
done
sudo iptables -I DOCKER-USER -s 172.31.250.0/24 -d 172.31.250.0/24 -j ACCEPT
# Serviços do próprio host (API, Amparo, SSH) passam pela chain INPUT:
sudo iptables -I INPUT -s 172.31.250.0/24 -j DROP
sudo apt install -y iptables-persistent && sudo netfilter-persistent save
```

O DNS do Docker continua funcionando (é resolvido pelo próprio daemon).

Para acompanhar:

```bash
systemctl list-timers hiraku-health.timer
journalctl -u hiraku-health.service -n 100
cat ~/hiraku/backend/ops/data/health.json
```

O `GH_TOKEN` deve ser um token _fine-grained_ com acesso **só** ao repositório
`hiraku`: Contents, Pull requests e Issues com leitura e escrita. Para rodar só
a saúde, sem reparo, use `HIRAKU_REPAIR=0` no `ops/.env`.
