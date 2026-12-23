import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from typing import TypeVar

from app.core.config import settings
from app.domain.schemas import (
    CatalogPage,
    Chapter,
    ChapterPages,
    GenreInfo,
    MangaSearchResult,
    SourceInfo,
)
from app.services.images import needs_proxy, proxy_url
from app.services.source_health import SourceHealth, source_health
from app.sources.base import BrowsableSource, CatalogOrder, SourceAdapter, SourceNotFoundError
from app.sources.content_filter import is_adult, is_blocked
from app.sources.genres import label_for
from app.sources.registry import SourceRegistry, default_registry

T = TypeVar("T")

MIN_PER_SOURCE = 12
# Teto de buscas em fontes rodando ao mesmo tempo, somando todos os clientes.
# Cada busca agregada abre uma por fonte; sem teto, muitos IPs juntos faziam
# a VM disparar centenas de pedidos de uma vez (e martelar as scans).
MAX_PARALLEL_SOURCE_SEARCHES = 40
MAX_CACHE_ITEMS = 5000
SEARCH_SOURCE_TIMEOUT_SECONDS = 8
# A busca segue em segundo plano depois do timeout acima, para gravar no cache.
# Este e o teto dela: sem ele uma fonte pendurada (5 paginas de 20 s) ficava
# segurando vaga do semaforo e as fontes boas passavam a responder vazio.
SEARCH_BACKGROUND_TIMEOUT_SECONDS = 20
# O catalogo e a primeira tela: melhor mostrar o que uma fonte deu do que
# esperar a outra.
BROWSE_SOURCE_TIMEOUT_SECONDS = 10
# As listas mudam algumas vezes por dia; 15 min poupam as fontes sem parecer velho.
BROWSE_TTL_SECONDS = 15 * 60

logger = logging.getLogger(__name__)


class MemoryTtlCache:
    def __init__(self, ttl_seconds: int) -> None:
        self.ttl_seconds = ttl_seconds
        self._items: dict[str, tuple[float, object]] = {}
        self._pending: dict[str, asyncio.Future] = {}

    async def get_or_set(self, key: str, factory: Callable[[], Awaitable[T]]) -> T:
        now = time.monotonic()
        item = self._items.get(key)
        if item and item[0] > now:
            return item[1]  # type: ignore[return-value]

        # Single-flight: pedidos iguais em paralelo esperam a mesma task. O
        # shield faz o timeout de quem chamou (wait_for) cancelar so a espera,
        # nao a busca: uma fonte que leva 9 s ainda grava no cache e responde
        # rapido no pedido seguinte. Erro nao e cacheado.
        task = self._pending.get(key)
        if task is None:
            task = asyncio.ensure_future(self._fill(key, factory))
            self._pending[key] = task
        return await asyncio.shield(task)

    async def _fill(self, key: str, factory: Callable[[], Awaitable[T]]) -> T:
        try:
            value = await factory()
        finally:
            self._pending.pop(key, None)
        now = time.monotonic()
        if len(self._items) >= MAX_CACHE_ITEMS:
            # Sem isso o dicionario so crescia: chave vencida nunca saia, e o
            # processo fica no ar por semanas.
            self._items = {k: v for k, v in self._items.items() if v[0] > now}
            if len(self._items) >= MAX_CACHE_ITEMS:
                oldest = sorted(self._items, key=lambda k: self._items[k][0])
                for stale in oldest[: len(oldest) // 2]:
                    del self._items[stale]
        self._items[key] = (now + self.ttl_seconds, value)
        return value


_search_slots: asyncio.Semaphore | None = None


async def _bounded(coro: Awaitable[T]) -> T:
    global _search_slots
    if _search_slots is None:
        _search_slots = asyncio.Semaphore(MAX_PARALLEL_SOURCE_SEARCHES)
    async with _search_slots:
        return await asyncio.wait_for(coro, SEARCH_BACKGROUND_TIMEOUT_SECONDS)


def _proxied(url: str | None) -> str | None:
    """Roteia a URL pelo proxy quando a fonte nao envia CORS."""
    if not url:
        return None
    return proxy_url(url) if needs_proxy(url) else url


class CatalogService:
    def __init__(
        self,
        registry: SourceRegistry,
        cache: MemoryTtlCache,
        health: SourceHealth | None = None,
    ) -> None:
        self.registry = registry
        self.cache = cache
        self.health = health
        self.browse_cache = MemoryTtlCache(ttl_seconds=BROWSE_TTL_SECONDS)

    def sources(self) -> list[SourceInfo]:
        return [adapter.info for adapter in self.registry.all()]

    async def search(
        self, query: str, source_id: str | None = None, limit: int = 10
    ) -> list[MangaSearchResult]:
        if source_id:
            adapters = [self.registry.get(source_id)]
        else:
            # Fonte que falhou na ultima rodada da rotina de saude fica fora da
            # busca agregada: so atrasaria a resposta para devolver vazio.
            failing = self.health.failing() if self.health else frozenset()
            adapters = [a for a in self.registry.all() if a.info.id not in failing]
            if not adapters:
                # Relatorio dizendo que tudo caiu e mais provavel ser problema
                # da propria rotina (rede da VM) do que de todas as fontes.
                adapters = self.registry.all()

        # Em multi-fonte cada adapter precisa trazer mais que `limit`: o
        # interleave descarta a cauda de cada pool, e pedir exatamente `limit`
        # deixaria uma fonte sem candidato ja na segunda rodada. O teto e alto
        # de proposito — as scans PT-BR tem catalogo pequeno e se esgotam
        # rapido, entao quem ainda tem candidato precisa poder preencher.
        #
        # Com muitas fontes, pedir 60 de cada uma fazia as Madara paginarem a
        # busca ate 5 vezes em sequencia e a busca agregada passava de 20 s.
        # O dobro do limite dividido entre as fontes (com piso) ja preenche o
        # interleave.
        per_source = (
            limit
            if source_id
            else min(60, max(MIN_PER_SOURCE, -(-limit * 2 // max(len(adapters), 1))))
        )

        async def _one(adapter) -> list[MangaSearchResult]:
            key = f"search:{adapter.info.id}:{query.strip().lower()}:{per_source}"
            try:
                lookup = self.cache.get_or_set(
                    key, lambda a=adapter: _bounded(a.search(query, per_source))
                )
                if source_id:
                    return await lookup
                # Em multi-fonte uma fonte lenta nao segura a resposta das outras.
                return await asyncio.wait_for(lookup, SEARCH_SOURCE_TIMEOUT_SECONDS)
            except TimeoutError:
                if source_id:
                    raise
                logger.warning(
                    "Busca em %s passou de %ss", adapter.info.id, SEARCH_SOURCE_TIMEOUT_SECONDS
                )
                return []
            except Exception:
                # Em busca de fonte unica o erro sobe: a rota responde "fonte
                # indisponivel" em vez de "nada encontrado". Em multi-fonte uma
                # fonte morta nao pode apagar o resultado das outras.
                if source_id:
                    raise
                logger.exception("Busca falhou em %s", adapter.info.id)
                return []

        batches = await asyncio.gather(*[_one(adapter) for adapter in adapters])
        allowed = [
            [item for item in batch if not is_blocked(item.title, item.source_id, *item.alt_titles)]
            for batch in batches
        ]
        ranked = self._interleave(allowed, limit)
        return [self._with_proxied_cover(result) for result in ranked]

    def _browsable(self) -> list[SourceAdapter]:
        return [a for a in self.registry.all() if isinstance(a, BrowsableSource)]

    def browse_genres(self) -> list[str]:
        genres: dict[str, None] = {}
        for adapter in self._browsable():
            genres.update(dict.fromkeys(adapter.browse_genres))
        return list(genres)

    async def browse(self, order: CatalogOrder, genre: str | None, page: int) -> CatalogPage:
        """Pagina do catalogo sem busca, somando as fontes que sabem listar.

        Uma fonte fora do ar nao derruba as outras; se todas falharem o erro
        sobe, para a tela dizer "fonte indisponivel" e nao "catalogo vazio".
        """
        failing = self.health.failing() if self.health else frozenset()
        candidates = [a for a in self._browsable() if not genre or genre in a.browse_genres]
        adapters = [a for a in candidates if a.info.id not in failing] or candidates

        async def _one(adapter) -> tuple[list[MangaSearchResult], bool]:
            key = f"browse:{adapter.info.id}:{order}:{genre}:{page}"
            return await asyncio.wait_for(
                self.browse_cache.get_or_set(
                    key, lambda: _bounded(adapter.browse(order, genre, page))
                ),
                BROWSE_SOURCE_TIMEOUT_SECONDS,
            )

        outcomes = await asyncio.gather(*[_one(a) for a in adapters], return_exceptions=True)
        batches: list[list[MangaSearchResult]] = []
        has_more = False
        errors: list[BaseException] = []
        for adapter, outcome in zip(adapters, outcomes):
            if isinstance(outcome, BaseException):
                logger.warning("Catalogo de %s falhou: %r", adapter.info.id, outcome)
                errors.append(outcome)
                continue
            items, more = outcome
            has_more = has_more or more
            batches.append(
                [i for i in items if not is_adult(i.title, i.source_id, *i.alt_titles, *i.genres)]
            )
        if errors and not batches:
            raise errors[0]

        total = sum(len(batch) for batch in batches)
        return CatalogPage(
            items=[self._with_proxied_cover(i) for i in self._interleave(batches, total)],
            page=page,
            has_more=has_more,
            genres=[GenreInfo(slug=slug, label=label_for(slug)) for slug in self.browse_genres()],
        )

    @staticmethod
    def _guard(*ids: str) -> None:
        if is_blocked(*ids):
            raise SourceNotFoundError("Nao encontrado")

    @staticmethod
    def _interleave(
        batches: list[list[MangaSearchResult]], limit: int
    ) -> list[MangaSearchResult]:
        """Intercala as fontes em vez de so ordenar por score.

        Ordenar o pool inteiro por score parece certo mas na pratica entrega
        so uma fonte: o MangaDex tem catalogo enorme e devolve `limit` titulos
        parecidos, todos com score alto, empurrando as scans PT-BR para fora
        do corte mesmo quando elas tem a obra. Rodada a rodada cada fonte poe
        seu melhor resultado ainda nao usado, entao o topo do ranking vira uma
        amostra de todas as fontes vivas e o resto preenche por score.
        """
        pools = [
            sorted(batch, key=lambda result: result.score, reverse=True)
            for batch in batches
            if batch
        ]

        picked: list[MangaSearchResult] = []
        seen: set[tuple[str, str]] = set()
        cursor = 0

        while len(picked) < limit and any(cursor < len(pool) for pool in pools):
            round_items = [pool[cursor] for pool in pools if cursor < len(pool)]
            # Dentro da rodada o score ainda manda: a fonte com o melhor
            # casamento aparece primeiro, so nao monopoliza a lista.
            for item in sorted(round_items, key=lambda result: result.score, reverse=True):
                key = (item.source, item.source_id)
                if key in seen:
                    continue
                seen.add(key)
                picked.append(item)
                if len(picked) == limit:
                    break
            cursor += 1

        return picked

    async def detail(self, source_id: str, source_manga_id: str) -> MangaSearchResult:
        self._guard(source_manga_id)
        adapter = self.registry.get(source_id)
        key = f"detail:{source_id}:{source_manga_id}"
        result = await self.cache.get_or_set(key, lambda: adapter.detail(source_manga_id))
        self._guard(result.title, *result.alt_titles)
        return self._with_proxied_cover(result)

    @staticmethod
    def _with_proxied_cover(result: MangaSearchResult) -> MangaSearchResult:
        proxied = _proxied(result.cover_url)
        if proxied == result.cover_url:
            return result
        return result.model_copy(update={"cover_url": proxied})

    async def chapters(self, source_id: str, source_manga_id: str, language: str) -> list[Chapter]:
        self._guard(source_manga_id)
        adapter = self.registry.get(source_id)
        key = f"chapters:{source_id}:{source_manga_id}:{language}"
        return await self.cache.get_or_set(
            key, lambda: adapter.chapters(source_manga_id, language=language)
        )

    async def pages(
        self, source_id: str, source_chapter_id: str, data_saver: bool = False
    ) -> ChapterPages:
        self._guard(source_chapter_id)
        adapter = self.registry.get(source_id)
        key = f"pages:{source_id}:{source_chapter_id}:{data_saver}"
        result = await self.cache.get_or_set(
            key, lambda: adapter.pages(source_chapter_id, data_saver=data_saver)
        )
        proxied = [_proxied(url) or url for url in result.page_urls]
        if proxied == result.page_urls:
            return result
        return result.model_copy(update={"page_urls": proxied})


_service = CatalogService(
    registry=default_registry(),
    cache=MemoryTtlCache(ttl_seconds=settings.cache_ttl_seconds),
    health=source_health,
)


def get_catalog_service() -> CatalogService:
    return _service
