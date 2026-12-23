import asyncio
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import httpx

from app.domain.schemas import MangaSearchResult
from app.ops.health import Capture, Report, classify
from app.services.catalog import CatalogService, MemoryTtlCache
from app.services.source_health import SourceHealth
from app.sources.registry import SourceRegistry


def _write(path, sources, generated=None):
    generated = generated or datetime.now(UTC)
    path.write_text(
        json.dumps({"generated_at": generated.isoformat(), "sources": sources}),
        encoding="utf-8",
    )


def test_fontes_que_falharam_sao_listadas(tmp_path):
    report = tmp_path / "health.json"
    _write(report, [{"source": "a", "ok": True}, {"source": "b", "ok": False}])

    assert SourceHealth(report).failing() == {"b"}


def test_relatorio_velho_nao_tira_ninguem_da_busca(tmp_path):
    report = tmp_path / "health.json"
    _write(report, [{"source": "b", "ok": False}], datetime.now(UTC) - timedelta(days=3))

    assert SourceHealth(report).failing() == frozenset()


def test_relatorio_ausente_ou_ilegivel_vale_como_tudo_saudavel(tmp_path):
    assert SourceHealth(tmp_path / "nao-existe.json").failing() == frozenset()
    quebrado = tmp_path / "health.json"
    quebrado.write_text("{nao e json", encoding="utf-8")
    assert SourceHealth(quebrado).failing() == frozenset()
    assert SourceHealth(None).failing() == frozenset()


class _FakeSource:
    def __init__(self, source_id):
        self.info = SimpleNamespace(id=source_id)
        self.calls = 0

    async def search(self, query, limit=10):
        self.calls += 1
        return [MangaSearchResult(source=self.info.id, source_id="x", title=query, score=1.0)]


def _service(tmp_path, failing):
    registry = SourceRegistry()
    sources = {sid: _FakeSource(sid) for sid in ("boa", "quebrada")}
    for src in sources.values():
        registry.register(src)
    report = tmp_path / "health.json"
    _write(report, [{"source": sid, "ok": sid not in failing} for sid in sources])
    service = CatalogService(registry, MemoryTtlCache(60), health=SourceHealth(report))
    return service, sources


def test_busca_agregada_pula_fonte_que_falhou(tmp_path):
    service, sources = _service(tmp_path, failing={"quebrada"})

    results = asyncio.run(service.search("naruto"))

    assert {r.source for r in results} == {"boa"}
    assert sources["quebrada"].calls == 0


def test_busca_em_fonte_especifica_ignora_o_relatorio(tmp_path):
    service, sources = _service(tmp_path, failing={"quebrada"})

    asyncio.run(service.search("naruto", source_id="quebrada"))

    assert sources["quebrada"].calls == 1


def test_se_tudo_falhou_a_busca_tenta_todas(tmp_path):
    service, sources = _service(tmp_path, failing={"boa", "quebrada"})

    asyncio.run(service.search("naruto"))

    assert sources["boa"].calls == 1 and sources["quebrada"].calls == 1


def _report_with(status, body):
    report = Report(source="x")
    report.captures = [Capture("https://x/", status, "text/html", "hcdn", body)]
    return report


def test_classifica_anti_bot_como_bloqueio():
    report = _report_with(403, "<title>Checking your browser before accessing</title>")
    assert classify(report, RuntimeError("busca vazia")) == "blocked"


def test_classifica_dns_ou_conexao_como_fora_do_ar():
    assert classify(Report(source="x"), httpx.ConnectError("dns")) == "down"


def test_html_diferente_e_quebra_consertavel():
    report = _report_with(200, "<html>layout novo</html>")
    assert classify(report, RuntimeError("busca vazia")) == "broken"


def test_403_sem_pagina_de_desafio_tambem_e_bloqueio():
    # Senao o "conserto" proposto seria mudar headers/UA para passar.
    assert classify(_report_with(403, "Forbidden"), RuntimeError("x")) == "blocked"
    assert classify(_report_with(429, ""), RuntimeError("x")) == "blocked"


def test_503_sem_desafio_e_fora_do_ar_e_nao_bloqueio():
    assert classify(_report_with(503, "Service Unavailable"), RuntimeError("x")) == "down"


def test_only_com_fonte_inexistente_falha_em_vez_de_passar_vazio():
    import pytest

    from app.ops.health import run

    with pytest.raises(SystemExit):
        asyncio.run(run(["fonte-que-nao-existe"]))
