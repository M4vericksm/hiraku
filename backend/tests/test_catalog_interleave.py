from app.domain.schemas import MangaSearchResult
from app.services.catalog import CatalogService


def _result(source: str, source_id: str, score: float) -> MangaSearchResult:
    return MangaSearchResult(
        source=source,
        source_id=source_id,
        title=f"{source}-{source_id}",
        score=score,
    )


def test_interleave_da_vez_a_cada_fonte_antes_de_repetir() -> None:
    """O caso que motivou o interleave: uma fonte com catalogo enorme devolve
    varios titulos de score alto e, num sort puro por score, ocuparia o corte
    inteiro. As primeiras posicoes tem que ser uma amostra das fontes vivas."""
    mangadex = [_result("mangadex", str(i), 0.9) for i in range(5)]
    scan_pt = [_result("mangalivre", "a", 0.5)]

    picked = CatalogService._interleave([mangadex, scan_pt], limit=3)

    assert [item.source for item in picked] == ["mangadex", "mangalivre", "mangadex"]


def test_interleave_ordena_por_score_dentro_da_rodada() -> None:
    baixo = [_result("mangadex", "a", 0.4)]
    alto = [_result("mangalivre", "b", 0.95)]

    picked = CatalogService._interleave([baixo, alto], limit=2)

    assert [item.source for item in picked] == ["mangalivre", "mangadex"]


def test_interleave_preenche_com_quem_sobrou_quando_fonte_esgota() -> None:
    """Scans PT-BR tem catalogo pequeno e se esgotam antes do limite; quem
    ainda tem candidato precisa preencher o resto em vez de truncar."""
    mangadex = [_result("mangadex", str(i), 0.9 - i / 100) for i in range(4)]
    scan_pt = [_result("mangalivre", "a", 0.5)]

    picked = CatalogService._interleave([mangadex, scan_pt], limit=5)

    assert len(picked) == 5
    assert sum(1 for item in picked if item.source == "mangalivre") == 1


def test_interleave_respeita_o_limite() -> None:
    batches = [[_result("mangadex", str(i), 0.9) for i in range(20)]]

    assert len(CatalogService._interleave(batches, limit=6)) == 6


def test_interleave_descarta_duplicata_da_mesma_fonte_e_id() -> None:
    # A mesma obra pode voltar em dois batches quando uma fonte responde por
    # mais de um adapter; (source, source_id) e a identidade real.
    repetido = _result("mangadex", "a", 0.9)

    picked = CatalogService._interleave([[repetido], [repetido]], limit=5)

    assert len(picked) == 1


def test_interleave_ignora_fontes_sem_resultado() -> None:
    vivo = [_result("mangadex", "a", 0.9)]

    picked = CatalogService._interleave([[], vivo, []], limit=5)

    assert [item.source_id for item in picked] == ["a"]


def test_interleave_sem_resultado_algum_devolve_lista_vazia() -> None:
    assert CatalogService._interleave([[], []], limit=5) == []


def test_slow_source_does_not_hold_the_aggregated_search(monkeypatch) -> None:
    import asyncio
    import time

    import app.services.catalog as catalog_module
    from app.domain.schemas import SourceInfo
    from app.services.catalog import MemoryTtlCache
    from app.sources.registry import SourceRegistry

    class Fake:
        def __init__(self, source_id: str, delay: float) -> None:
            self._id = source_id
            self._delay = delay

        @property
        def info(self) -> SourceInfo:
            return SourceInfo(id=self._id, name=self._id)

        async def search(self, query: str, limit: int = 10):
            await asyncio.sleep(self._delay)
            return [_result(self._id, "1", 0.9)]

    registry = SourceRegistry()
    registry.register(Fake("rapida", 0))
    registry.register(Fake("lenta", 5))
    monkeypatch.setattr(catalog_module, "SEARCH_SOURCE_TIMEOUT_SECONDS", 0.2)

    service = CatalogService(registry, MemoryTtlCache(ttl_seconds=60))
    started = time.monotonic()
    results = asyncio.run(service.search("x", limit=10))
    assert time.monotonic() - started < 2
    assert [r.source for r in results] == ["rapida"]


def test_cache_drops_expired_and_stays_bounded(monkeypatch) -> None:
    import asyncio

    import app.services.catalog as catalog_module
    from app.services.catalog import MemoryTtlCache

    monkeypatch.setattr(catalog_module, "MAX_CACHE_ITEMS", 10)
    cache = MemoryTtlCache(ttl_seconds=60)

    async def fill() -> None:
        for index in range(25):
            await cache.get_or_set(f"k{index}", lambda i=index: asyncio.sleep(0, result=i))

    asyncio.run(fill())
    assert len(cache._items) <= 10
    assert "k24" in cache._items  # o mais novo sempre fica


def test_fonte_lenta_grava_no_cache_mesmo_apos_o_timeout(monkeypatch) -> None:
    """O wait_for cancela so a espera: a busca termina em segundo plano e o
    pedido seguinte responde do cache."""
    import asyncio

    import app.services.catalog as catalog_module
    from app.domain.schemas import SourceInfo
    from app.services.catalog import MemoryTtlCache
    from app.sources.registry import SourceRegistry

    calls = 0

    class Lenta:
        info = SourceInfo(id="lenta", name="lenta")

        async def search(self, query: str, limit: int = 10):
            nonlocal calls
            calls += 1
            await asyncio.sleep(0.3)
            return [_result("lenta", "1", 0.9)]

    registry = SourceRegistry()
    registry.register(Lenta())
    monkeypatch.setattr(catalog_module, "SEARCH_SOURCE_TIMEOUT_SECONDS", 0.05)
    service = CatalogService(registry, MemoryTtlCache(ttl_seconds=60))

    async def scenario():
        primeira = await service.search("x", limit=10)
        await asyncio.sleep(0.4)
        segunda = await service.search("x", limit=10)
        return primeira, segunda

    primeira, segunda = asyncio.run(scenario())
    assert primeira == []
    assert [r.source for r in segunda] == ["lenta"]
    assert calls == 1


def test_buscas_iguais_em_paralelo_disparam_um_pedido_so() -> None:
    import asyncio

    from app.services.catalog import MemoryTtlCache

    cache = MemoryTtlCache(ttl_seconds=60)
    calls = 0

    async def factory():
        nonlocal calls
        calls += 1
        await asyncio.sleep(0.05)
        return 42

    async def scenario():
        return await asyncio.gather(*(cache.get_or_set("k", factory) for _ in range(5)))

    assert asyncio.run(scenario()) == [42] * 5
    assert calls == 1


def test_erro_nao_fica_no_cache() -> None:
    import asyncio

    import pytest

    from app.services.catalog import MemoryTtlCache

    cache = MemoryTtlCache(ttl_seconds=60)

    async def falha():
        raise RuntimeError("fora do ar")

    async def ok():
        return "voltou"

    with pytest.raises(RuntimeError):
        asyncio.run(cache.get_or_set("k", falha))
    assert asyncio.run(cache.get_or_set("k", ok)) == "voltou"


def test_busca_de_fonte_unica_propaga_o_erro() -> None:
    import asyncio

    import httpx
    import pytest

    from app.domain.schemas import SourceInfo
    from app.services.catalog import MemoryTtlCache
    from app.sources.registry import SourceRegistry

    class Bloqueada:
        info = SourceInfo(id="bloqueada", name="bloqueada")

        async def search(self, query: str, limit: int = 10):
            request = httpx.Request("GET", "https://exemplo.test/")
            raise httpx.HTTPStatusError(
                "403", request=request, response=httpx.Response(403, request=request)
            )

    registry = SourceRegistry()
    registry.register(Bloqueada())
    service = CatalogService(registry, MemoryTtlCache(ttl_seconds=60))

    with pytest.raises(httpx.HTTPStatusError):
        asyncio.run(service.search("x", source_id="bloqueada"))
    assert asyncio.run(service.search("x")) == []


def test_fonte_pendurada_devolve_a_vaga_da_busca(monkeypatch) -> None:
    """A busca que segue em segundo plano tem teto: sem ele, fontes penduradas
    ocupavam todas as vagas e as boas passavam a responder vazio."""
    import asyncio

    import app.services.catalog as catalog_module
    from app.domain.schemas import SourceInfo
    from app.services.catalog import MemoryTtlCache
    from app.sources.registry import SourceRegistry

    class Pendurada:
        info = SourceInfo(id="pendurada", name="pendurada")

        async def search(self, query: str, limit: int = 10):
            await asyncio.sleep(60)

    class Boa:
        info = SourceInfo(id="boa", name="boa")

        async def search(self, query: str, limit: int = 10):
            return [_result("boa", query, 0.9)]

    registry = SourceRegistry()
    registry.register(Pendurada())
    registry.register(Boa())
    monkeypatch.setattr(catalog_module, "SEARCH_SOURCE_TIMEOUT_SECONDS", 0.05)
    monkeypatch.setattr(catalog_module, "SEARCH_BACKGROUND_TIMEOUT_SECONDS", 0.1)
    monkeypatch.setattr(catalog_module, "_search_slots", asyncio.Semaphore(2))
    service = CatalogService(registry, MemoryTtlCache(ttl_seconds=60))

    async def scenario():
        await asyncio.gather(*(service.search(f"q{i}") for i in range(2)))
        await asyncio.sleep(0.15)
        return await service.search("depois")

    assert [r.source for r in asyncio.run(scenario())] == ["boa"]
