"""Saude das fontes: roda o caminho completo de leitura em cada adapter.

Para cada fonte: busca -> detalhe da obra -> lista de capitulos -> paginas do
primeiro capitulo -> download da primeira imagem. Mede o tempo de cada passo,
aponta onde quebrou e classifica a falha:

- ``blocked``: o site respondeu com desafio anti-bot (403/429/503 + pagina de
  "checking your browser"). Nao se contorna anti-bot; a fonte deve sair.
- ``down``: DNS nao resolve, conexao recusada ou 5xx persistente.
- ``broken``: o site responde, mas o adapter nao entende mais o HTML/JSON.
  E o caso que a rotina de reparo (``ops/repair.py``) tenta consertar.

Para fontes que falham, grava as ultimas respostas HTTP (URL, status e o
comeco do corpo) em ``<saida>.captures/<fonte>.json``: e o material que o
reparo usa para entender o que mudou no site.

    python -m app.ops.health                         # tabela no terminal
    python -m app.ops.health --json data/health.json # grava o relatorio

A API le o relatorio (``HIRAKU_HEALTH_FILE``) e tira da busca agregada as
fontes que falharam, ate a proxima rodada passar. Sai com codigo 1 se alguma
fonte falhar.
"""

import argparse
import asyncio
import contextvars
import json
import sys
import time
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import httpx

from app.core import http
from app.services.images import fetch_image, needs_proxy, upstream_headers
from app.sources.registry import default_registry

QUERIES = ("one piece", "solo leveling", "a", "the")
STEP_TIMEOUT = 25.0
SLOW_STEP = 8.0
MAX_CAPTURES = 4
MAX_CAPTURE_BODY = 60_000

ANTIBOT_MARKERS = (
    "checking your browser",
    "just a moment",
    "cf-chl",
    "challenge-platform",
    "captcha",
    "ddos-guard",
    "attention required",
)

_current_source: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "health_source", default=None
)


@dataclass
class Capture:
    url: str
    status: int
    content_type: str
    server: str
    body: str


@dataclass
class Report:
    source: str
    ok: bool = False
    kind: str | None = None  # blocked | down | broken
    failed_step: str | None = None
    error: str | None = None
    query: str | None = None
    manga: str | None = None
    chapters: int = 0
    pages: int = 0
    timings: dict[str, float] = field(default_factory=dict)
    slow_steps: list[str] = field(default_factory=list)
    captures: list[Capture] = field(default_factory=list)


_reports: dict[str, Report] = {}


async def _capture_response(response: httpx.Response) -> None:
    """Hook do httpx: guarda as respostas da fonte que esta sendo testada."""
    source = _current_source.get()
    if not source or source not in _reports:
        return
    ctype = response.headers.get("content-type", "")
    body = ""
    if not ctype.startswith("image/"):
        try:
            await response.aread()
            body = response.text[:MAX_CAPTURE_BODY]
        except Exception:  # noqa: BLE001 - captura e best effort
            body = "<corpo indisponivel>"
    captures = _reports[source].captures
    captures.append(
        Capture(
            url=str(response.request.url),
            status=response.status_code,
            content_type=ctype,
            server=response.headers.get("server", ""),
            body=body,
        )
    )
    del captures[:-MAX_CAPTURES]


def classify(report: Report, exc: BaseException) -> str:
    for cap in report.captures:
        # 401/403/429 e sempre bloqueio: mesmo sem pagina de desafio conhecida,
        # o "conserto" seria mudar headers/UA/cookie para passar, o que o
        # projeto nao faz. 503 so conta com marcador (pode ser so instabilidade).
        if cap.status in (401, 403, 429):
            return "blocked"
        text = cap.body.lower()
        if cap.status == 503 and any(m in text for m in ANTIBOT_MARKERS):
            return "blocked"
    if isinstance(exc, httpx.ConnectError | httpx.ConnectTimeout):
        return "down"
    if report.captures and all(c.status >= 500 for c in report.captures):
        return "down"
    return "broken"


async def timed(report: Report, step: str, coro):
    started = time.perf_counter()
    try:
        return await asyncio.wait_for(coro, STEP_TIMEOUT)
    finally:
        elapsed = round(time.perf_counter() - started, 2)
        report.timings[step] = round(report.timings.get(step, 0) + elapsed, 2)
        if elapsed >= SLOW_STEP and step not in report.slow_steps:
            report.slow_steps.append(step)


async def check(adapter) -> Report:
    report = Report(source=adapter.info.id)
    _reports[report.source] = report
    _current_source.set(report.source)
    step = "search"
    try:
        results = []
        for query in QUERIES:
            results = await timed(report, "search", adapter.search(query, 10))
            if results:
                report.query = query
                break
        if not results:
            raise RuntimeError("busca sem resultados para todas as consultas de teste")

        # Prefere a primeira obra que tenha capitulos (algumas vem vazias).
        chapters = []
        for item in results[:3]:
            step = "detail"
            detail = await timed(report, "detail", adapter.detail(item.source_id))
            report.manga = f"{detail.title} ({item.source_id})"
            step = "chapters"
            chapters = await timed(report, "chapters", adapter.chapters(item.source_id))
            if chapters:
                break
        report.chapters = len(chapters)
        if not chapters:
            raise RuntimeError("nenhuma das 3 primeiras obras tem capitulos")

        step = "pages"
        pages = await timed(report, "pages", adapter.pages(chapters[0].source_id))
        report.pages = len(pages.page_urls)
        if not pages.page_urls:
            raise RuntimeError("capitulo sem paginas")

        step = "image"
        url = pages.page_urls[0]
        if needs_proxy(url):
            data, ctype = await timed(report, "image", fetch_image(url, http.get_client()))
        else:
            # Host com CORS aberto: o navegador busca direto, sem o proxy.
            resp = await timed(
                report, "image", http.get_client().get(url, headers=upstream_headers(url))
            )
            resp.raise_for_status()
            data, ctype = resp.content, resp.headers.get("content-type", "")
        if len(data) < 1024:
            raise RuntimeError(f"imagem suspeita: {len(data)} bytes ({ctype})")

        report.ok = True
    except Exception as exc:  # noqa: BLE001 - o objetivo e registrar qualquer falha
        report.failed_step = step
        msg = str(exc) or type(exc).__name__
        report.error = f"{type(exc).__name__}: {msg[:300]}"
        report.kind = classify(report, exc)
    return report


async def run(only: list[str] | None = None) -> list[Report]:
    _reports.clear()
    await http.startup()
    client = http.get_client()
    client.event_hooks["response"].append(_capture_response)
    try:
        adapters = default_registry().all()
        if only:
            adapters = [a for a in adapters if a.info.id in only]
            missing = set(only) - {a.info.id for a in adapters}
            if missing:
                # Sem isso, um id trocado no registry fazia a validacao passar
                # sem testar nada (all([]) e True).
                raise SystemExit(f"fontes inexistentes: {sorted(missing)}")
        reports = await asyncio.gather(*(check(a) for a in adapters))
    finally:
        client.event_hooks["response"].remove(_capture_response)
        await http.shutdown()
    return sorted(reports, key=lambda r: (r.ok, r.source))


def write_report(reports: list[Report], path: Path) -> None:
    """Grava o resumo (lido pela API) e as capturas das fontes que falharam."""
    path.parent.mkdir(parents=True, exist_ok=True)
    captures_dir = path.with_suffix(".captures")
    captures_dir.mkdir(exist_ok=True)
    summary = []
    for r in reports:
        item = asdict(r)
        item.pop("captures")
        summary.append(item)
        cap_file = captures_dir / f"{r.source}.json"
        if r.ok:
            cap_file.unlink(missing_ok=True)
        else:
            cap_file.write_text(
                json.dumps([asdict(c) for c in r.captures], ensure_ascii=False, indent=1),
                encoding="utf-8",
            )
    payload = {"generated_at": datetime.now(UTC).isoformat(), "sources": summary}
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)  # troca atomica: a API nunca le um arquivo pela metade


def print_table(reports: list[Report]) -> None:
    for r in reports:
        status = "OK   " if r.ok else "FALHA"
        total = sum(r.timings.values())
        line = f"{status} {r.source:16} {total:6.1f}s  cap={r.chapters:<4} pag={r.pages:<3}"
        if r.slow_steps:
            line += f" lento:{','.join(r.slow_steps)}"
        if not r.ok:
            line += f"  <{r.kind}> [{r.failed_step}] {r.error}"
        print(line)
    ok = sum(r.ok for r in reports)
    print(f"\n{ok}/{len(reports)} fontes funcionando de ponta a ponta")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--json", type=Path, help="grava o relatorio em JSON")
    parser.add_argument("--only", nargs="*", help="ids de fontes para testar")
    args = parser.parse_args()

    reports = asyncio.run(run(args.only))
    print_table(reports)
    if args.json:
        write_report(reports, args.json)
    return 0 if all(r.ok for r in reports) else 1


if __name__ == "__main__":
    sys.exit(main())
