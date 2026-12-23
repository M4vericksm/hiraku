from pydantic import BaseModel, Field, HttpUrl


class SourceInfo(BaseModel):
    id: str
    name: str
    supports_search: bool = True
    supports_pages: bool = True
    risk: str = "medium"


class GenreInfo(BaseModel):
    """Genero canonic com o rotulo em portugues que o frontend exibe."""

    slug: str
    label: str


class MangaSearchResult(BaseModel):
    source: str
    source_id: str
    title: str
    alt_titles: list[str] = Field(default_factory=list)
    description: str | None = None
    # URL absoluta da fonte, ou caminho relativo do nosso proxy ("/image?url=...")
    # quando a fonte nao envia cabecalho CORS.
    cover_url: str | None = None
    language: str | None = None
    # Generos normalizados (ver `sources/genres.py`). Vazio quando a fonte nao
    # expoe generos naquele endpoint — a busca do MangaLivre, por exemplo, so
    # devolve titulo e capa.
    genres: list[str] = Field(default_factory=list)
    # Numero do capitulo mais novo, quando a listagem da fonte ja o traz.
    latest_chapter: str | None = None
    score: float = Field(default=0, ge=0, le=1)


class CatalogPage(BaseModel):
    """Uma pagina do catalogo navegavel (sem busca)."""

    items: list[MangaSearchResult]
    page: int
    has_more: bool
    # Generos que da para filtrar; o frontend monta os botoes a partir daqui.
    genres: list[GenreInfo] = Field(default_factory=list)


class Chapter(BaseModel):
    source: str
    source_id: str
    manga_source_id: str
    title: str | None = None
    chapter: str | None = None
    volume: str | None = None
    language: str | None = None
    pages: int | None = None
    external_url: HttpUrl | None = None
    normalized_number: float | None = None
    sort_key: tuple[int, float, str]


class ChapterPages(BaseModel):
    source: str
    source_chapter_id: str
    page_urls: list[str]
    data_saver: bool = False
