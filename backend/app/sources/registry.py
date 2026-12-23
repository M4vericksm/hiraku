from app.sources.base import SourceAdapter
from app.sources.blogger import BLOGGER_SITES, BloggerSource
from app.sources.dropescan import DropeScanSource
from app.sources.madara import MadaraSource
from app.sources.mangaflix import MangaFlixSource
from app.sources.mangalivre import MangaLivreSource
from app.sources.mangalivreblog import MangaLivreBlogSource
from app.sources.montetai import MonteTaiSource


class UnknownSourceError(ValueError):
    pass


class SourceRegistry:
    def __init__(self) -> None:
        self._sources: dict[str, SourceAdapter] = {}

    def register(self, adapter: SourceAdapter) -> None:
        self._sources[adapter.info.id] = adapter

    def get(self, source_id: str) -> SourceAdapter:
        adapter = self._sources.get(source_id)
        if not adapter:
            raise UnknownSourceError(f"Fonte desconhecida: {source_id}")
        return adapter

    def all(self) -> list[SourceAdapter]:
        return list(self._sources.values())


# Sites Madara em PT-BR. Todos verificados respondendo com markup do tema
# (`wp-content/themes/madara`, blocos `c-tabs-item__content`) e com a listagem
# de capitulos vindo pelo AJAX do tema. Sao scans pequenas: domino e markup
# mudam sem aviso, por isso `risk="high"`.
# Fora do registro (verificado em 24/11/2026):
# - MangaDex: o MD@Home responde 404 a pedido vindo do site (origem ou Referer
#   do github.io) e as capas ficam atras de desafio anti-bot. Como o app e
#   usado pelo navegador, as obras nao abriam.
# - leituramanga.net: a rota de capitulos responde 429 com espera de 15 min ja
#   no primeiro pedido, mesmo com o limite geral sobrando. Sem capitulos, a
#   busca so mostraria obras que nao abrem.
# - leitor.kamisama.com.br virou pagina "Em breve", sem catalogo.
# - ghostscan.xyz nao resolve mais em DNS.
# - ninjacomics.xyz e hanamiheaven.org ficaram atras do anti-bot da Hostinger,
#   que devolve 403 para requisicoes de servidor. Nao contornamos protecao
#   anti-bot: se o site bloqueia, a fonte sai.
# - euphoriascan.com entrou atras do mesmo anti-bot da Hostinger em 12/2026
#   (403 com "Checking your browser"), detectado pela rotina de saude.
# toonlivre.com saiu do ar (o dominio nao resolve mais em DNS). Ficava so
# gastando o timeout de cada busca para sempre devolver lista vazia.
PTBR_MADARA_SOURCES = (
    # id, nome, base_url, manga_paths (opcional; default ("manga",))
    # montetai saiu daqui em 12/2026: trocou o Madara por um tema proprio e tem
    # adapter dedicado (`MonteTaiSource`), registrado abaixo.
    ("arthurscan", "Arthur Scan", "https://arthurscan.xyz"),
    # Fleur Blanche voltou em dominio novo (o antigo, fbsquadx.com, caiu).
    ("fleurblanche", "Fleur Blanche", "https://squadxfbs.com"),
    # O inkapk.net ainda responde, mas os links de capitulo e as imagens ja
    # apontam para o dominio novo (o canonical das paginas tambem).
    ("inkapk", "Inka PK", "https://inka.noveltraduz.com", ("obras",)),
    # mangalivre.blog nao entra aqui: roda WordPress com tema proprio, nao
    # Madara. Tem adapter dedicado (`MangaLivreBlogSource`), registrado abaixo.
    # mangalivre.org ficou de fora, e nao por catalogo: ele lista ~12k obras
    # (contra 753 do .blog), mas nenhuma abre. O bundle da SPA chama
    # `GET /api/v1/chapters/${id}` e essa rota devolve 404 para todo id — o
    # UUID e o legacyId, na obra recem-atualizada e na mais favoritada, com e
    # sem Origin/Referer do proprio site. A rota de leitor que o bundle monta
    # (`/ler/<slug>/online/<legacyId>/<numero>`) serve so o HTML vazio da SPA
    # (1390 bytes, zero <img>), entao nao ha nem o que raspar. Catalogo que
    # nao entrega pagina nao e conteudo: registrar so encheria a busca de
    # resultados que dao erro ao abrir.
    # mangalivre.net nao e fonte: hoje e uma landing de despedida ("Paz e
    # adeus") apontando para MangaPlus, Comikey, JBC e Toomics. Nao tem
    # catalogo — qualquer path responde a mesma home de 14 KB.
    # toonlivre.net redireciona 302 para www.mangalivre.net (dominio que nao
    # e nosso). Sem conteudo proprio, a busca sempre voltava vazia e so
    # gastava timeout — mesma razao pela qual toonlivre.com ja saiu.
)


def default_registry() -> SourceRegistry:
    registry = SourceRegistry()
    # A ordem desempata a busca. O MangaLivre fica depois dos outros gerais: em
    # 12/2026 muitas obras dele (Berserk, Bleach, Solo Leveling...) listam os
    # capitulos, mas as imagens sumiram do servidor do site (404).
    registry.register(MangaLivreBlogSource())
    registry.register(MangaFlixSource())
    registry.register(DropeScanSource())
    registry.register(MonteTaiSource())
    registry.register(MangaLivreSource())
    for site in BLOGGER_SITES:
        registry.register(BloggerSource(site))
    for source_def in PTBR_MADARA_SOURCES:
        source_id, name, base_url = source_def[:3]
        # A 4a posicao so aparece em quem nao serve as obras sob /manga/
        # (ex.: inkapk usa /obras/); sem ela vale o default do MadaraSource.
        extra = {"manga_paths": source_def[3]} if len(source_def) > 3 else {}
        registry.register(
            MadaraSource(source_id=source_id, name=name, base_url=base_url, **extra)
        )
    return registry
