"""Adapter da Monte Tai (montetaiscanlator.xyz).

O site trocou o tema Madara por um tema proprio (classes `mtv-*`), com as obras
em `/obra/` no lugar de `/manga/`. Os slugs de obra e capitulo continuam os
mesmos, entao o que ja estava salvo na estante segue abrindo.

- novidades: GET /                                   (18 obras atualizadas)
- busca:     GET /?s=...&post_type=wp-manga&mt_page=N   (18 obras por pagina)
- obra:      GET /obra/{slug}/
- capitulos: GET /obra/{slug}/?mt_chapter_page=N        (60 por pagina)
- paginas:   GET /obra/{slug}/{capitulo}/

As imagens ficam em `cdn.montetaiscanlator.xyz` e passam pelo proxy.
"""

import asyncio
import re

import httpx

from app.core.http import get_client
from app.domain.schemas import Chapter, ChapterPages, MangaSearchResult, SourceInfo
from app.sources.base import CatalogOrder
from app.sources.madara import (
    BROWSER_HEADERS,
    ID_SEPARATOR,
    _chapter_label,
    _first_match,
    _strip_tags,
)
from app.sources.normalization import chapter_sort_key, parse_chapter_number, title_score

BASE_URL = "https://montetaiscanlator.xyz"
MAX_SEARCH_PAGES = 4
# 60 por pagina: 30 paginas cobrem 1800 capitulos. O teto so existe para um
# numero absurdo na paginacao nao virar uma rajada de pedidos ao site.
MAX_CHAPTER_PAGES = 30
MAX_PARALLEL_CHAPTER_PAGES = 4

_CARD_RE = re.compile(r'<article class="mtv-card[^"]*">(.*?)</article>', re.DOTALL)
_UPDATE_RE = re.compile(r'<article class="mtv-update-card[^"]*">(.*?)</article>', re.DOTALL)
_CARD_LINK_RE = re.compile(r'href="[^"]*/obra/([^/"?#]+)/?"')
_CHAPTER_RE = re.compile(
    r'<a class="mtv-chapter[^"]*" href="[^"]*/obra/([^/"?#]+)/([^/"?#]+)/?"[^>]*>(.*?)</a>',
    re.DOTALL,
)
_PAGE_COUNT_RE = re.compile(r"Página\s+\d+\s+de\s+(\d+)\s*</span>")
_PAGE_IMAGE_RE = re.compile(r'<figure class="mtv-page"[^>]*>\s*<img[^>]*?\ssrc="\s*(https?://[^"]+?)\s*"')


class MonteTaiSource:
    # A home nao filtra por genero.
    browse_genres: tuple[str, ...] = ()

    @property
    def info(self) -> SourceInfo:
        return SourceInfo(id="montetai", name="Monte Tai", risk="high")

    async def search(self, query: str, limit: int = 10) -> list[MangaSearchResult]:
        results: dict[str, MangaSearchResult] = {}
        for page in range(1, MAX_SEARCH_PAGES + 1):
            params = {"s": query, "post_type": "wp-manga"}
            if page > 1:
                params["mt_page"] = str(page)
            try:
                text = await self._get("/", params)
            except httpx.HTTPError:
                # Da segunda pagina em diante, o que ja veio vale mais que o erro.
                if page == 1:
                    raise
                break
            for result in self._parse_cards(text, query):
                results.setdefault(result.source_id, result)
            if len(results) >= limit or page >= _page_count(text):
                break
        return sorted(results.values(), key=lambda item: item.score, reverse=True)[:limit]

    async def browse(
        self, order: CatalogOrder, genre: str | None, page: int
    ) -> tuple[list[MangaSearchResult], bool]:
        """So a lista "Ultimas obras atualizadas" da home, que nao tem paginas."""
        if order != "recentes" or genre or page > 1:
            return [], False
        text = await self._get("/")
        items = []
        for card in _UPDATE_RE.findall(text):
            link = _CARD_LINK_RE.search(card)
            title = _strip_tags(_first_match(card, (r"<h3[^>]*>\s*(.*?)\s*</h3>",)) or "")
            if not link or not title:
                continue
            chapter = _strip_tags(
                _first_match(card, (r'mtv-update-chapter-label">\s*(.*?)\s*</span>',)) or ""
            )
            number = re.search(r"\d+(?:[.,]\d+)?", chapter)
            items.append(
                MangaSearchResult(
                    source=self.info.id,
                    source_id=link.group(1),
                    title=title,
                    cover_url=_first_match(card, (r'<img[^>]*?\ssrc="(https?://[^"]+)"',)),
                    latest_chapter=number.group(0).replace(",", ".") if number else None,
                )
            )
        return items, False

    def _parse_cards(self, text: str, query: str) -> list[MangaSearchResult]:
        found = []
        for card in _CARD_RE.findall(text):
            link = _CARD_LINK_RE.search(card)
            title = _strip_tags(_first_match(card, (r"<h3[^>]*>\s*(.*?)\s*</h3>",)) or "")
            if not link or not title:
                continue
            found.append(
                MangaSearchResult(
                    source=self.info.id,
                    source_id=link.group(1),
                    title=title,
                    cover_url=_first_match(card, (r'<img[^>]*?\ssrc="(https?://[^"]+)"',)),
                    score=title_score(query, [title]),
                )
            )
        return found

    async def detail(self, manga_source_id: str) -> MangaSearchResult:
        text = await self._get(f"/obra/{manga_source_id}/")
        title = _first_match(text, (r'<h1 id="mtv-work-title"[^>]*>\s*(.*?)\s*</h1>',))
        description = _first_match(
            text, (r'<div class="mtv-work-synopsis-copy">\s*(.*?)\s*</div>',)
        )
        return MangaSearchResult(
            source=self.info.id,
            source_id=manga_source_id,
            title=_strip_tags(title) if title else manga_source_id,
            cover_url=_first_match(
                text, (r'<img class="mtv-work-cover"[^>]*?\ssrc="(https?://[^"]+)"',)
            ),
            description=_strip_tags(description) if description else None,
            score=1.0,
        )

    async def chapters(self, manga_source_id: str, language: str = "pt-br") -> list[Chapter]:
        # O site e monolingue (pt-br); `language` e ignorado de proposito.
        path = f"/obra/{manga_source_id}/"
        first = await self._get(path)
        slots = asyncio.Semaphore(MAX_PARALLEL_CHAPTER_PAGES)

        async def fetch(page: int) -> str:
            async with slots:
                return await self._get(path, {"mt_chapter_page": str(page)})

        last = min(_page_count(first), MAX_CHAPTER_PAGES)
        rest = await asyncio.gather(*(fetch(page) for page in range(2, last + 1)))

        chapters: dict[str, Chapter] = {}
        for text in (first, *rest):
            for manga_slug, chapter_slug, body in _CHAPTER_RE.findall(text):
                if manga_slug != manga_source_id or chapter_slug in chapters:
                    continue
                label = _chapter_label(chapter_slug)
                title = _first_match(
                    body, (r'<span class="mtv-chapter-title">\s*(.*?)\s*</span>',)
                )
                title = re.sub(r"\s+", " ", _strip_tags(title or "")) or label
                chapters[chapter_slug] = Chapter(
                    source=self.info.id,
                    source_id=f"{manga_source_id}{ID_SEPARATOR}{chapter_slug}",
                    manga_source_id=manga_source_id,
                    title=title,
                    chapter=label,
                    language="pt-br",
                    normalized_number=parse_chapter_number(label, title),
                    sort_key=chapter_sort_key(label, title),
                )
        return sorted(chapters.values(), key=lambda item: item.sort_key)

    async def pages(self, chapter_source_id: str, data_saver: bool = False) -> ChapterPages:
        manga_id, _, chapter_id = chapter_source_id.partition(ID_SEPARATOR)
        text = await self._get(f"/obra/{manga_id}/{chapter_id}/") if chapter_id else ""
        return ChapterPages(
            source=self.info.id,
            source_chapter_id=chapter_source_id,
            page_urls=_PAGE_IMAGE_RE.findall(text),
            data_saver=data_saver,
        )

    async def _get(self, path: str, params: dict[str, str] | None = None) -> str:
        response = await get_client().get(
            f"{BASE_URL}{path}", params=params, headers=BROWSER_HEADERS
        )
        response.raise_for_status()
        return response.text


def _page_count(text: str) -> int:
    match = _PAGE_COUNT_RE.search(text)
    return int(match.group(1)) if match else 1
