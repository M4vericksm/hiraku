"""Catalogo navegavel: listagem das fontes, soma, filtro e rota. Sem rede."""

import asyncio

import httpx
import pytest
from fastapi.testclient import TestClient

from app.api.routes import get_catalog_service
from app.domain.schemas import MangaSearchResult, SourceInfo
from app.main import app
from app.services.catalog import CatalogService, MemoryTtlCache
from app.sources.base import SourceNotFoundError
from app.sources.content_filter import is_adult, is_blocked
from app.sources.dropescan import DropeScanSource
from app.sources.mangalivreblog import MangaLivreBlogSource
from app.sources.montetai import MonteTaiSource
from app.sources.registry import SourceRegistry

BLOG = "https://mangalivre.blog"
NEXT = '<a class="next page-numbers" href="#">›</a>'


def _home_card(slug: str, title: str, chapter: str = "372") -> str:
    return (
        f'<article class="home-manga-card"><a class="home-manga-cover" href="{BLOG}/manga/{slug}/">'
        f'<img src="{BLOG}/wp-content/uploads/{slug}.jpg" class="manga-cover-img" alt="x"></a>'
        f'<div class="home-card-body"><h3><a href="{BLOG}/manga/{slug}/">{title}</a></h3>'
        f'<a href="{BLOG}/capitulo/{slug}-capitulo-{chapter}/"><span>▣ Cap. {chapter}</span></a>'
        f'<a href="{BLOG}/capitulo/{slug}-capitulo-1/"><span>▣ Cap. 1</span></a></div></article>'
    )


def _genre_card(slug: str, title: str, classes: str) -> str:
    return (
        f'<article id="post-1" class="post-1 manga {classes}"><a href="{BLOG}/manga/{slug}/">'
        f'<div class="manga-card-image"><img src="{BLOG}/{slug}.jpg" alt="x">'
        f'<span class="chapter-number">Cap. 84</span></div>'
        f'<h3 class="manga-card-title">{title}</h3></a></article>'
    )


def _use(monkeypatch, handler) -> list[str]:
    asked: list[str] = []

    def wrapped(request: httpx.Request) -> httpx.Response:
        asked.append(str(request.url))
        return handler(request)

    client = httpx.AsyncClient(transport=httpx.MockTransport(wrapped))
    for module in ("mangalivreblog", "montetai", "dropescan"):
        monkeypatch.setattr(f"app.sources.{module}.get_client", lambda: client)
    return asked


def test_blog_le_populares_com_capitulo_mais_novo(monkeypatch) -> None:
    asked = _use(
        monkeypatch,
        lambda r: httpx.Response(200, text=_home_card("blue-lock", "Blue &#8217;Lock") + NEXT),
    )
    items, more = asyncio.run(MangaLivreBlogSource().browse("populares", None, 2))
    assert asked == [f"{BLOG}/manga/page/2/?ordem=popular"]
    assert more is True
    assert [(i.source_id, i.title, i.latest_chapter) for i in items] == [
        ("blue-lock", "Blue ’Lock", "372")
    ]
    assert items[0].cover_url == f"{BLOG}/wp-content/uploads/blue-lock.jpg"


def test_blog_por_genero_junta_duas_paginas_e_le_generos_da_classe(monkeypatch) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/genre/acao/page/3/":
            return httpx.Response(200, text=_genre_card("a", "A", "genre-acao genre-2") + NEXT)
        cards = _genre_card("b", "B", "genre-acao genre-artes-marciais")
        return httpx.Response(200, text=cards + _genre_card("c", "C", "genre-acao genre-hentai"))

    asked = _use(monkeypatch, handler)
    items, more = asyncio.run(MangaLivreBlogSource().browse("recentes", "action", 2))
    assert asked == [f"{BLOG}/genre/acao/page/3/", f"{BLOG}/genre/acao/page/4/"]
    assert [i.source_id for i in items] == ["a", "b"]
    assert items[1].genres == ["action", "martial-arts"]
    assert more is False


def test_blog_recentes_comeca_pela_home_e_segue_no_arquivo(monkeypatch) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/":
            grid = f'<div class="home-latest-grid">{_home_card("nova", "Nova")}</div></section>'
            return httpx.Response(200, text=_home_card("popular", "Popular") + grid)
        return httpx.Response(200, text=_home_card("antiga", "Antiga"))

    asked = _use(monkeypatch, handler)
    source = MangaLivreBlogSource()
    first, more = asyncio.run(source.browse("recentes", None, 1))
    assert [i.source_id for i in first] == ["nova"] and more is True
    second, more = asyncio.run(source.browse("recentes", None, 2))
    assert [i.source_id for i in second] == ["antiga"] and more is False
    assert asked == [f"{BLOG}/", f"{BLOG}/manga/?ordem=recentes"]


def test_blog_depois_da_ultima_pagina_e_fim_e_nao_erro(monkeypatch) -> None:
    _use(monkeypatch, lambda r: httpx.Response(404))
    assert asyncio.run(MangaLivreBlogSource().browse("recentes", None, 99)) == ([], False)
    with pytest.raises(httpx.HTTPStatusError):
        asyncio.run(MangaLivreBlogSource().browse("recentes", None, 1))


def test_blog_sem_capa_busca_na_pagina_da_obra(monkeypatch) -> None:
    async def cover(self, manga_source_id):
        return f"{BLOG}/real.jpg"

    card = _genre_card("x", "X", "genre-acao").replace(f"{BLOG}/x.jpg", f"{BLOG}/no-cover.jpg")
    _use(monkeypatch, lambda r: httpx.Response(200, text=card))
    monkeypatch.setattr(MangaLivreBlogSource, "_cover_from_page", cover)
    items, _ = asyncio.run(MangaLivreBlogSource().browse("recentes", "action", 1))
    assert items[0].cover_url == f"{BLOG}/real.jpg"


def test_blog_detalhe_nao_usa_o_quadro_cinza_como_capa(monkeypatch) -> None:
    html = f'<h1>X</h1><div class="manga-cover"><img src="{BLOG}/wp/no-cover.jpg"></div>'
    _use(monkeypatch, lambda r: httpx.Response(200, text=html))
    assert asyncio.run(MangaLivreBlogSource().detail("x")).cover_url is None


def test_montetai_le_as_ultimas_atualizacoes_da_home(monkeypatch) -> None:
    site = "https://montetaiscanlator.xyz"
    html = (
        f'<article class="mtv-update-card mtv-update-card--snow"><a class="mtv-update-cover" '
        f'href="{site}/obra/obra-x/"><img src="https://cdn.montetaiscanlator.xyz/x.png"></a>'
        f'<h3><a href="{site}/obra/obra-x/">Obra X</a></h3>'
        f'<a href="{site}/obra/obra-x/capitulo-66/">'
        f'<span class="mtv-update-chapter-label">Capitulo 66</span></a></article>'
    )
    asked = _use(monkeypatch, lambda r: httpx.Response(200, text=html))
    items, more = asyncio.run(MonteTaiSource().browse("recentes", None, 1))
    assert [(i.source_id, i.title, i.latest_chapter) for i in items] == [("obra-x", "Obra X", "66")]
    assert more is False
    # Sem ranking, genero ou segunda pagina: nem pergunta ao site.
    for args in (("populares", None, 1), ("recentes", "action", 1), ("recentes", None, 2)):
        assert asyncio.run(MonteTaiSource().browse(*args)) == ([], False)
    assert len(asked) == 1


def test_dropescan_esconde_obra_sem_capitulo(monkeypatch) -> None:
    data = {
        "data": [
            {"ObraId": "1", "Title": "Vazia", "ChaptersCount": 0},
            {"ObraId": "2", "Title": "Cheia", "ChaptersCount": 3},
            {"ObraId": "3", "Title": "Sem o campo"},
        ]
    }
    _use(monkeypatch, lambda r: httpx.Response(200, json=data))
    found = asyncio.run(DropeScanSource().search("x"))
    assert {item.title for item in found} == {"Cheia", "Sem o campo"}


def test_filtro_de_titulos() -> None:
    assert is_blocked("Loli Alguma Coisa")
    assert is_blocked("alguma-loli-coisa")
    assert not is_blocked("Lolita", "Xamã", "Shotaro no Diario", "Exploliação")
    assert is_adult("Obra Sem Censura", "") and is_adult("x", "Hentai") and is_adult("Obra +18")
    assert is_adult("trapped-in-the-academys-eroge")
    assert not is_adult("Blue Lock", "Capítulo 18", "One Piece")


class _Fake:
    def __init__(self, source_id: str, items=(), error: Exception | None = None, genres=("action",)):
        self.info = SourceInfo(id=source_id, name=source_id)
        self.browse_genres = genres
        self.error = error
        self.items = [
            MangaSearchResult(source=source_id, source_id=i.lower().replace(" ", "-"), title=i)
            for i in items
        ]
        self.calls = 0

    async def browse(self, order, genre, page):
        self.calls += 1
        if self.error:
            raise self.error
        return self.items, page < 2

    async def search(self, query, limit=10):
        return self.items

    async def detail(self, manga_source_id):
        return self.items[0]


class _SearchOnly:
    info = SourceInfo(id="so-busca", name="So busca")


def _service(*adapters) -> CatalogService:
    registry = SourceRegistry()
    for adapter in adapters:
        registry.register(adapter)
    return CatalogService(registry, MemoryTtlCache(60))


def test_browse_intercala_filtra_adulto_e_guarda_em_cache() -> None:
    one = _Fake("um", ["A", "Hentai X", "B"])
    two = _Fake("dois", ["C"], genres=())
    service = _service(one, two, _SearchOnly())

    async def run():
        first = await service.browse("recentes", None, 1)
        await service.browse("recentes", None, 1)
        by_genre = await service.browse("recentes", "action", 2)
        return first, by_genre

    first, by_genre = asyncio.run(run())
    assert [i.title for i in first.items] == ["A", "C", "B"]
    assert first.has_more is True
    assert [(g.slug, g.label) for g in first.genres] == [("action", "Ação")]
    # A fonte que nao filtra por genero nao entra quando ha genero.
    assert [i.title for i in by_genre.items] == ["A", "B"]
    assert by_genre.has_more is False
    assert (one.calls, two.calls) == (2, 1)


def test_browse_sobrevive_a_uma_fonte_fora_do_ar_mas_nao_a_todas() -> None:
    down = _Fake("caiu", error=httpx.ConnectError("x"))
    page = asyncio.run(_service(down, _Fake("ok", ["A"])).browse("recentes", None, 1))
    assert [i.title for i in page.items] == ["A"]
    with pytest.raises(httpx.ConnectError):
        asyncio.run(_service(down).browse("recentes", None, 1))


def test_bloqueado_some_da_busca_e_nao_abre_por_link() -> None:
    service = _service(_Fake("um", ["Loli X", "Hentai Y"]))
    # Adulto continua na busca; o bloqueado, nao.
    assert [i.title for i in asyncio.run(service.search("x"))] == ["Hentai Y"]
    for call in (
        service.detail("um", "loli-x"),
        service.detail("um", "123"),  # id opaco: quem denuncia e o titulo
        service.chapters("um", "loli-x", "pt-br"),
        service.pages("um", "loli-x___capitulo-1"),
    ):
        with pytest.raises(SourceNotFoundError):
            asyncio.run(call)


def test_rota_do_catalogo() -> None:
    service = _service(_Fake("um", ["A"]))
    app.dependency_overrides[get_catalog_service] = lambda: service
    try:
        with TestClient(app) as client:
            ok = client.get("/catalog", params={"order": "populares", "genre": "action"})
            assert ok.status_code == 200
            assert ok.json()["items"][0]["title"] == "A"
            assert client.get("/catalog", params={"genre": "../x"}).status_code == 422
            assert client.get("/catalog", params={"order": "x"}).status_code == 422
            assert client.get("/catalog", params={"page": 0}).status_code == 422
            service.registry.get("um").error = httpx.ReadTimeout("x")
            down = client.get("/catalog", params={"page": 2})
            assert down.status_code == 502
            assert down.json() == {"detail": "Fonte indisponivel no momento"}
    finally:
        app.dependency_overrides.clear()
