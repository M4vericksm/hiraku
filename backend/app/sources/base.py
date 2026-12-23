from typing import Literal, Protocol, runtime_checkable

from app.domain.schemas import Chapter, ChapterPages, MangaSearchResult, SourceInfo


class SourceNotFoundError(LookupError):
    """A fonte respondeu, mas a obra/capitulo pedido nao existe nela (vira 404)."""


CatalogOrder = Literal["recentes", "populares"]


class SourceAdapter(Protocol):
    @property
    def info(self) -> SourceInfo:
        raise NotImplementedError

    async def search(self, query: str, limit: int = 10) -> list[MangaSearchResult]:
        raise NotImplementedError

    async def detail(self, manga_source_id: str) -> MangaSearchResult:
        raise NotImplementedError

    async def chapters(self, manga_source_id: str, language: str = "pt-br") -> list[Chapter]:
        raise NotImplementedError

    async def pages(self, chapter_source_id: str, data_saver: bool = False) -> ChapterPages:
        raise NotImplementedError


@runtime_checkable
class BrowsableSource(Protocol):
    """Fonte que tambem lista obras sem busca, para o catalogo navegavel."""

    # Generos canonicos (ver `genres.py`) que a fonte sabe filtrar.
    browse_genres: tuple[str, ...]

    async def browse(
        self, order: CatalogOrder, genre: str | None, page: int
    ) -> tuple[list[MangaSearchResult], bool]:
        """Devolve as obras da pagina e se existe uma proxima."""
        raise NotImplementedError
