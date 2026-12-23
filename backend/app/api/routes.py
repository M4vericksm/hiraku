import asyncio
import logging
import re
from urllib.parse import urlparse

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response

from app.core.http import get_image_client
from app.domain.schemas import (
    CatalogPage,
    Chapter,
    ChapterPages,
    GenreInfo,
    MangaSearchResult,
    SourceInfo,
)
from app.services.catalog import CatalogService, get_catalog_service
from app.services.images import ImageProxyError, fetch_image, is_allowed
from app.sources.base import CatalogOrder
from app.sources.genres import CANONICAL
from app.sources.registry import UnknownSourceError

router = APIRouter()
logger = logging.getLogger(__name__)

# Ids de obra/capitulo viram pedaco de URL nas fontes. Ids reais sao slugs,
# uuids ou numeros (ate ~80 caracteres), as vezes com letra acentuada ou
# japonesa (slug do WordPress chega decodificado). Barra, ?, ;, espaco, # e &
# sao lixo ou tentativa de mexer no caminho: 404 antes de sair pedido externo.
_SAFE_ID = re.compile(r"[\w.~%-]{1,300}")
_SAFE_SOURCE = re.compile(r"[a-z0-9]{1,40}")


def _check_ids(source: str, *ids: str) -> None:
    if not _SAFE_SOURCE.fullmatch(source) or not all(_SAFE_ID.fullmatch(i) for i in ids):
        raise HTTPException(status_code=404, detail="Nao encontrado")


def _source_unavailable(exc: Exception) -> HTTPException:
    """Falha da fonte externa nao e culpa do cliente: responde 502.

    O detalhe (URL interna, mensagem do httpx) fica so no log do servidor.
    """
    logger.warning("Fonte indisponivel: %s", exc)
    return HTTPException(status_code=502, detail="Fonte indisponivel no momento")


def _from_upstream_status(exc: httpx.HTTPStatusError, not_found: str) -> HTTPException:
    """404 da fonte e "nao existe" (404); o resto e fonte com problema (502)."""
    if exc.response.status_code == 404:
        return HTTPException(status_code=404, detail=not_found)
    return _source_unavailable(exc)


@router.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/sources", response_model=list[SourceInfo])
async def sources(service: CatalogService = Depends(get_catalog_service)) -> list[SourceInfo]:
    return service.sources()


@router.get("/genres", response_model=list[GenreInfo])
async def genres() -> list[GenreInfo]:
    """Catalogo de generos conhecidos, para o frontend montar o filtro.

    E a lista canonica inteira, nao so os generos presentes nos resultados: o
    filtro precisa existir antes da primeira busca.
    """
    return [GenreInfo(slug=slug, label=label) for slug, label in CANONICAL.items()]


@router.get("/catalog", response_model=CatalogPage)
async def catalog(
    order: CatalogOrder = Query(default="recentes"),
    genre: str | None = Query(default=None, max_length=40),
    page: int = Query(default=1, ge=1, le=60),
    service: CatalogService = Depends(get_catalog_service),
) -> CatalogPage:
    if genre and genre not in service.browse_genres():
        raise HTTPException(status_code=422, detail="Genero sem listagem")
    try:
        return await service.browse(order, genre, page)
    except (httpx.HTTPError, TimeoutError, ValueError) as exc:
        raise _source_unavailable(exc) from exc


@router.get("/manga/search", response_model=list[MangaSearchResult])
async def search_manga(
    q: str = Query(..., min_length=2, max_length=100),
    source: str | None = Query(default=None),
    # Teto alto porque `limit` e o total agregado de todas as fontes, nao por
    # fonte: com cinco fontes vivas, 30 ja da poucas obras de cada uma.
    limit: int = Query(default=10, ge=1, le=60),
    service: CatalogService = Depends(get_catalog_service),
) -> list[MangaSearchResult]:
    try:
        return await service.search(q, source_id=source, limit=limit)
    except UnknownSourceError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (httpx.HTTPError, TimeoutError, ValueError) as exc:
        # ValueError: a fonte respondeu HTML (manutencao) numa rota JSON. Sem
        # isso virava 500, que sai sem CORS e o app le como "sem conexao".
        raise _source_unavailable(exc) from exc


@router.get("/manga/{source}/{source_manga_id}", response_model=MangaSearchResult)
async def manga_detail(
    source: str,
    source_manga_id: str,
    service: CatalogService = Depends(get_catalog_service),
) -> MangaSearchResult:
    _check_ids(source, source_manga_id)
    try:
        return await service.detail(source, source_manga_id)
    except UnknownSourceError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except httpx.HTTPStatusError as exc:
        raise _from_upstream_status(exc, "Manga nao encontrado") from exc
    except httpx.HTTPError as exc:
        raise _source_unavailable(exc) from exc


@router.get("/manga/{source}/{source_manga_id}/chapters", response_model=list[Chapter])
async def manga_chapters(
    source: str,
    source_manga_id: str,
    language: str = Query(default="pt-br"),
    service: CatalogService = Depends(get_catalog_service),
) -> list[Chapter]:
    _check_ids(source, source_manga_id)
    try:
        return await service.chapters(source, source_manga_id, language=language)
    except UnknownSourceError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except httpx.HTTPStatusError as exc:
        raise _from_upstream_status(exc, "Manga nao encontrado") from exc
    except httpx.HTTPError as exc:
        raise _source_unavailable(exc) from exc


@router.get("/chapters/{source}/{source_chapter_id}/pages", response_model=ChapterPages)
async def chapter_pages(
    source: str,
    source_chapter_id: str,
    data_saver: bool = Query(default=False),
    service: CatalogService = Depends(get_catalog_service),
) -> ChapterPages:
    _check_ids(source, source_chapter_id)
    try:
        return await service.pages(source, source_chapter_id, data_saver=data_saver)
    except UnknownSourceError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except httpx.HTTPStatusError as exc:
        raise _from_upstream_status(exc, "Capitulo nao encontrado") from exc
    except httpx.HTTPError as exc:
        raise _source_unavailable(exc) from exc


# Cada imagem pode ocupar ate MAX_IMAGE_BYTES em memoria; sem teto de
# concorrencia, uma rajada de downloads offline estoura o mem_limit do container.
MAX_PARALLEL_IMAGES = 12
_image_slots = asyncio.Semaphore(MAX_PARALLEL_IMAGES)

# Teto por site, menor que o geral: uma CDN lenta (30 s por imagem) enche so as
# vagas dela, e a capa ou a pagina de outra fonte continua passando.
MAX_PARALLEL_IMAGES_PER_SITE = 8
_site_slots: dict[str, asyncio.Semaphore] = {}


def _site_slot(url: str) -> asyncio.Semaphore:
    # Conta por dominio, sem o subdominio, e so para quem esta na allowlist:
    # assim o dicionario tem tamanho fixo, seja qual for a URL pedida.
    host = (urlparse(url).hostname or "").lower() if is_allowed(url) else ""
    site = ".".join(host.split(".")[-2:])
    return _site_slots.setdefault(site, asyncio.Semaphore(MAX_PARALLEL_IMAGES_PER_SITE))


@router.get("/image")
async def image(request: Request, url: str = Query(..., min_length=8)) -> Response:
    """Serve imagens das fontes que nao enviam CORS.

    Necessario para o download offline: o navegador bloqueia `fetch()` em
    imagens sem CORS, mesmo quando elas carregam normalmente numa tag <img>.
    """
    try:
        async with _site_slot(url), _image_slots:
            if await request.is_disconnected():
                # Trocou de capitulo enquanto esperava na fila: nao baixa a toa.
                return Response(status_code=499)
            content, content_type = await fetch_image(url, get_image_client())
    except ImageProxyError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except httpx.HTTPError as exc:
        raise _source_unavailable(exc) from exc

    return Response(
        content=content,
        media_type=content_type,
        headers={"Cache-Control": "public, max-age=86400"},
    )
