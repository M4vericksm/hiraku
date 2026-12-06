"""Saude das fontes: roda o caminho completo de leitura em cada adapter.

Para cada fonte: busca -> detalhe da obra -> lista de capitulos -> paginas do
primeiro capitulo -> download da primeira imagem. Mede o tempo de cada passo e
aponta onde quebrou. Bate na rede de verdade, por isso fica fora do pytest.

    cd backend && python health_sources.py            # tabela no terminal
    python health_sources.py --json saude.json        # tambem grava JSON

Sai com codigo 1 se alguma fonte falhar, para servir de rotina agendada (CI).
"""

import argparse
import asyncio
import json
import sys
import time
from dataclasses import asdict, dataclass, field

from app.core import http
from app.services.images import fetch_image, needs_proxy, upstream_headers
from app.sources.registry import default_registry

QUERIES = ("one piece", "solo leveling", "a", "the")
STEP_TIMEOUT = 25.0
SLOW_STEP = 8.0


@dataclass
class Report:
    source: str
    ok: bool = False
    failed_step: str | None = None
    error: str | None = None
    query: str | None = None
    manga: str | None = None
    chapters: int = 0
    pages: int = 0
    timings: dict[str, float] = field(default_factory=dict)
    slow_steps: list[str] = field(default_factory=list)


async def timed(report: Report, step: str, coro):
    started = time.perf_counter()
    try:
        return await asyncio.wait_for(coro, STEP_TIMEOUT)
    finally:
        elapsed = round(time.perf_counter() - started, 2)
        report.timings[step] = elapsed
        if elapsed >= SLOW_STEP:
            report.slow_steps.append(step)


async def check(adapter) -> Report:
    report = Report(source=adapter.info.id)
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
        report.error = f"{type(exc).__name__}: {msg[:160]}"
    return report


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--json", help="grava o relatorio em JSON")
    parser.add_argument("--only", nargs="*", help="ids de fontes para testar")
    args = parser.parse_args()

    await http.startup()
    try:
        adapters = default_registry().all()
        if args.only:
            adapters = [a for a in adapters if a.info.id in args.only]
        reports = await asyncio.gather(*(check(a) for a in adapters))
    finally:
        await http.shutdown()

    reports.sort(key=lambda r: (r.ok, r.source))
    for r in reports:
        status = "OK  " if r.ok else "FALHA"
        total = sum(r.timings.values())
        line = f"{status} {r.source:16} {total:6.1f}s  cap={r.chapters:<4} pag={r.pages:<3}"
        if r.slow_steps:
            line += f" lento:{','.join(r.slow_steps)}"
        if not r.ok:
            line += f"  [{r.failed_step}] {r.error}"
        print(line)
    ok = sum(r.ok for r in reports)
    print(f"\n{ok}/{len(reports)} fontes funcionando de ponta a ponta")

    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump([asdict(r) for r in reports], f, ensure_ascii=False, indent=2)
    return 0 if ok == len(reports) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
