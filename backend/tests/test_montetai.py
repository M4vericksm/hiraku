"""Testes da Monte Tai sem rede; o HTML e reduzido das paginas reais do site."""

import asyncio

import httpx
import pytest

import app.core.http as http_module
from app.sources.montetai import MonteTaiSource
from app.sources.registry import default_registry

SITE = "https://montetaiscanlator.xyz"


def _card(slug: str, title: str) -> str:
    return (
        f'<article class="mtv-card"><a href="{SITE}/obra/{slug}/"><div class="mtv-card-art">'
        f'<img src="https://cdn.montetaiscanlator.xyz/monte-tai/media/1/{slug}.webp" alt=""'
        f' loading="lazy"></div><h3>{title}</h3><p>Em andamento</p></a></article>'
    )


def _chapter(slug: str, number: int) -> str:
    return f"""
    <a class="mtv-chapter" href="{SITE}/obra/{slug}/capitulo-{number}/">
      <span class="mtv-work-chapter-copy">
        <span class="mtv-chapter-title">
            Capitulo {number}                              </span>
        <time datetime="2026-04-02T09:54:31+00:00">02/04/2026</time></span>
    </a>"""


def _pagination(page: int, total: int) -> str:
    return f'<nav class="mtv-pagination"><span>Página {page} de {total}</span></nav>'


def _work(chapters: str, page: int, total: int) -> str:
    return f"""
    <img class="mtv-hero-bg" src="https://cdn.montetaiscanlator.xyz/fundo.png" alt="">
    <img class="mtv-work-cover" src="https://cdn.montetaiscanlator.xyz/capa.png" alt="Capa">
    <a class="mtv-button mtv-work-read" href="{SITE}/obra/obra-um/capitulo-1/">Iniciar</a>
    <h1 id="mtv-work-title">Obra &amp; Um</h1>
    <div class="mtv-work-synopsis-copy"><p>Era uma vez.</p>
    </div>
    <section id="mtv-chapters">{chapters}{_pagination(page, total)}</section>"""


@pytest.fixture
def site(monkeypatch):
    pedidos: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        pedidos.append(str(request.url))
        params = request.url.params
        if request.url.path == "/":
            if params.get("mt_page") == "2":
                return httpx.Response(429)
            return httpx.Response(
                200, text=_card("obra-um", "Obra Um") + _card("dois", "Dois &#8211; B") + _pagination(1, 3)
            )
        if request.url.path == "/obra/obra-um/":
            if params.get("mt_chapter_page") == "2":
                return httpx.Response(200, text=_work(_chapter("obra-um", 1), 2, 2))
            novos = _chapter("obra-um", 10) + _chapter("obra-um", 2) + _chapter("outra", 99)
            return httpx.Response(200, text=_work(novos, 1, 2))
        if request.url.path == "/obra/obra-um/capitulo-10/":
            paginas = "".join(
                f'<figure class="mtv-page" id="image-{i}"><img src="https://cdn.monte'
                f'taiscanlator.xyz/manga/{i}.webp" alt="Página {i}" loading="lazy"></figure>'
                for i in (1, 2)
            )
            return httpx.Response(200, text=f'<img src="{SITE}/logo.png">{paginas}')
        return httpx.Response(404)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(http_module, "_client", client)
    return pedidos


def test_busca_le_os_cards_e_aguenta_falha_na_segunda_pagina(site):
    found = asyncio.run(MonteTaiSource().search("obra um", limit=10))
    assert [(r.source_id, r.title) for r in found] == [("obra-um", "Obra Um"), ("dois", "Dois – B")]
    assert found[0].cover_url.endswith("/obra-um.webp")


def test_detalhe_usa_a_capa_e_nao_o_fundo(site):
    work = asyncio.run(MonteTaiSource().detail("obra-um"))
    assert (work.title, work.description) == ("Obra & Um", "Era uma vez.")
    assert work.cover_url == "https://cdn.montetaiscanlator.xyz/capa.png"


def test_capitulos_juntam_as_paginas_da_lista_em_ordem_numerica(site):
    chapters = asyncio.run(MonteTaiSource().chapters("obra-um"))
    assert [c.chapter for c in chapters] == ["1", "2", "10"]
    assert chapters[-1].title == "Capitulo 10"
    # Mesmo formato de id do adapter antigo: leituras salvas continuam abrindo.
    assert chapters[-1].source_id == "obra-um___capitulo-10"
    assert len(site) == 2


def test_paginas_so_do_leitor(site):
    pages = asyncio.run(MonteTaiSource().pages("obra-um___capitulo-10"))
    assert pages.page_urls == [
        "https://cdn.montetaiscanlator.xyz/manga/1.webp",
        "https://cdn.montetaiscanlator.xyz/manga/2.webp",
    ]


def test_obra_inexistente_sobe_o_404_da_fonte(site):
    with pytest.raises(httpx.HTTPStatusError):
        asyncio.run(MonteTaiSource().detail("nao-existe"))


def test_registro_usa_o_adapter_proprio():
    assert isinstance(default_registry().get("montetai"), MonteTaiSource)
