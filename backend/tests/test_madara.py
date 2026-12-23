"""Testes do parsing do adapter Madara, sem rede.

Os fragmentos de HTML abaixo sao reduzidos de paginas reais dos sites
registrados — cada um representa uma variacao de markup que ja quebrou uma
extracao (lazyload em data-src, generos sem bloco genres-content, capitulos
so via AJAX).
"""

import asyncio

import httpx
import pytest

import app.core.http as http_module
from app.sources.madara import (
    MadaraSource,
    _chapter_label,
    _extract_genres,
    _extract_post_id,
    _image_url,
)

SOURCE = MadaraSource(source_id="teste", name="Teste", base_url="https://exemplo.test")


def test_chapter_label_normaliza_prefixo_e_decimal() -> None:
    assert _chapter_label("capitulo-01") == "01"
    assert _chapter_label("capitulo-16-5") == "16.5"
    assert _chapter_label("chapter-7") == "7"
    # Slug sem numero fica intacto em vez de virar "one.shot.especial".
    assert _chapter_label("one-shot-especial") == "one-shot-especial"


def test_image_url_prefere_data_src_sobre_placeholder() -> None:
    attrs = 'id="image-0" src="data:image/gif;base64,R0lGOD" data-src="https://cdn.test/1.jpg"'
    assert _image_url(attrs) == "https://cdn.test/1.jpg"


def test_image_url_aceita_src_quebrado_em_linhas() -> None:
    # O tema indenta o valor do atributo; sem strip a URL sai com \n e \t.
    assert _image_url('id="image-0" src="\n\t\thttps://cdn.test/01.jpg"') == "https://cdn.test/01.jpg"


def test_extract_genres_do_bloco_padrao() -> None:
    html = '<div class="genres-content"><a href="#">Ação</a><a href="#">Aventura</a></div>'
    assert _extract_genres(html) == ["Ação", "Aventura"]


def test_extract_genres_por_link_quando_nao_ha_bloco() -> None:
    html = '<a href="https://exemplo.test/genero/acao/">Ação</a>'
    assert _extract_genres(html) == ["Ação"]


def test_extract_post_id_para_o_ajax_legado() -> None:
    assert _extract_post_id('<body class="postid-268 manga">') == "268"


def test_parse_chapter_links_ignora_feed_e_atalhos() -> None:
    html = (
        '<a href="https://exemplo.test/manga/obra/feed/">RSS</a>'
        '<a href="https://exemplo.test/manga/obra/capitulo-02/">Capítulo 02</a>'
        '<a href="https://exemplo.test/manga/obra/capitulo-01/">Iniciar leitura</a>'
    )
    # "Iniciar leitura" aponta para um capitulo real, mas nao e a listagem —
    # se contasse, o fallback AJAX nunca rodaria.
    assert SOURCE._parse_chapter_links(html, "obra") == [("capitulo-02", "Capítulo 02")]


def test_parse_chapter_links_escapa_o_slug_do_cliente() -> None:
    # Um "." no slug nao pode virar coringa e casar outro manga.
    html = '<a href="https://exemplo.test/manga/aXb/capitulo-01/">Cap 1</a>'
    assert SOURCE._parse_chapter_links(html, "a.b") == []


def test_slug_from_url_respeita_paths_alternativos() -> None:
    source = MadaraSource("s", "S", "https://exemplo.test", manga_paths=("obra", "manga"))
    assert source._slug_from_url("https://exemplo.test/obra/minha-obra/") == "minha-obra"
    assert source._slug_from_url("https://exemplo.test/manga/outra/") == "outra"
    assert source._slug_from_url("https://exemplo.test/autor/fulano/") is None


def test_capitulos_divididos_em_temporadas(monkeypatch):
    # A Fleur Blanche poe a temporada no caminho; sem isso a obra vinha vazia.
    lista = "".join(
        f'<li class="wp-manga-chapter"><a href="https://exemplo.test/manga/obra/{slug}/">'
        f" {title} </a></li>"
        for slug, title in (
            ("2a-temporada/side-story-1", "Side Story 1"),
            ("2a-temporada/capitulo-2", "Capítulo 2"),
            ("1a-temporada/capitulo-1", "Capítulo 1"),
        )
    )
    imagem = '<img class="wp-manga-chapter-img" src="https://exemplo.test/1.webp">'

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/manga/obra/":
            return httpx.Response(200, text=lista)
        if request.url.path == "/manga/obra/2a-temporada/capitulo-2/":
            return httpx.Response(200, text=imagem)
        return httpx.Response(404)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(http_module, "_client", client)
    chapters = asyncio.run(SOURCE.chapters("obra"))
    assert [c.source_id for c in chapters] == [
        "obra___1a-temporada___capitulo-1",
        "obra___2a-temporada___capitulo-2",
        "obra___2a-temporada___side-story-1",
    ]
    assert chapters[1].chapter == "2"
    pages = asyncio.run(SOURCE.pages(chapters[1].source_id))
    assert pages.page_urls == ["https://exemplo.test/1.webp"]


GRID_SEARCH_HTML = """
<div class="page-listing-item"><div class="page-item-detail manga  ">
  <div class="item-thumb c-image-hover">
    <a href="https://flowermangas.net/manga/obra-um/" title="Obra Um">
      <img src="https://flowermangas.net/wp-content/uploads/um.jpg" /></a>
  </div>
</div></div>
"""

MANGA_ITEM_SEARCH_HTML = """
<div class="search-lists"><div class="manga__item ">
  <div class="manga__thumb"><a href="https://arthurscan.xyz/manga/obra-dois/">
    <img src="https://arthurscan.xyz/wp-content/uploads/dois.webp" /></a></div>
  <div class="manga__content"><div class="post-title font-title"><h2>
    <a href="https://arthurscan.xyz/manga/obra-dois/"> Obra &amp; Dois </a>
  </h2></div></div>
</div></div>
"""


@pytest.mark.parametrize(
    ("markup", "slug", "title"),
    [
        (GRID_SEARCH_HTML, "obra-um", "Obra Um"),
        (MANGA_ITEM_SEARCH_HTML, "obra-dois", "Obra & Dois"),
    ],
)
def test_search_understands_grid_and_manga_item_layouts(monkeypatch, markup, slug, title):
    # Variantes do Madara (Flower Mangas, Arthur Scan) nao usam o bloco
    # `c-tabs-item__content`; sem isso a busca voltava sempre vazia.
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, text=markup))
    )
    monkeypatch.setattr(http_module, "_client", client)
    source = MadaraSource(source_id="x", name="X", base_url="https://example.com")
    found = asyncio.run(source._search_page("obra", 1))
    assert [(item[0], item[1]) for item in found] == [(slug, title)]


@pytest.mark.parametrize("falha", [404, 429, 503, "timeout"])
def test_falha_na_segunda_pagina_mantem_o_que_ja_veio(monkeypatch, falha):
    pagina = "".join(
        f'<div class="page-item-detail"><a href="https://exemplo.test/manga/obra-{i}/"'
        f' title="Obra {i}"></a></div>'
        for i in range(10)
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if "/page/2/" not in request.url.path:
            return httpx.Response(200, text=pagina)
        if falha == "timeout":
            raise httpx.ReadTimeout("lento", request=request)
        return httpx.Response(falha)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(http_module, "_client", client)
    assert len(asyncio.run(SOURCE.search("obra", limit=12))) == 10


def test_falha_na_primeira_pagina_sobe_como_erro(monkeypatch):
    client = httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(403)))
    monkeypatch.setattr(http_module, "_client", client)
    with pytest.raises(httpx.HTTPStatusError):
        asyncio.run(SOURCE.search("obra"))
