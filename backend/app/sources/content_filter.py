"""Filtro de titulos.

Dois niveis:

- ``is_blocked``: conteudo que sexualiza menores. Nao aparece em lugar nenhum
  do app, nem abre por link direto.
- ``is_adult``: conteudo adulto. Fica fora da vitrine do catalogo, que qualquer
  um ve ao abrir o app, mas continua na busca.

As fontes nao marcam isso de forma confiavel (o MangaLivre Blog mostra titulos
adultos na propria home sem nenhum aviso), entao o titulo e os generos sao o que
ha para olhar. Um titulo que nao se denuncia ainda passa.
"""

import re
from collections.abc import Iterable

_BLOCKED = re.compile(r"\b(?:loli|lolis|lolicon|shota|shotas|shotacon)\b", re.IGNORECASE)
_ADULT = re.compile(
    r"\b(?:hentai|ecchi|eroge|pornhwa|porn[oô]?|er[oó]tic[oa]?|smut|sexo|adulto|milf|netorare|ntr"
    r"|sem censura|uncensored)\b|\+18|\b18\+",
    re.IGNORECASE,
)


def _matches(pattern: re.Pattern[str], texts: Iterable[str]) -> bool:
    # O id da obra e um slug: hifen e sublinhado viram espaco para as palavras
    # ficarem separadas (`_` conta como letra no \b).
    return any(pattern.search(re.sub(r"[-_]+", " ", text)) for text in texts if text)


def is_blocked(*texts: str) -> bool:
    return _matches(_BLOCKED, texts)


def is_adult(*texts: str) -> bool:
    return is_blocked(*texts) or _matches(_ADULT, texts)
