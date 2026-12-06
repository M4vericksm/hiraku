"""Leitura do relatorio de saude das fontes (gerado por ``app.ops.health``).

A busca agregada consulta todas as fontes e espera a mais lenta (ate o timeout
por fonte). Uma fonte quebrada so gasta tempo e devolve vazio. Com o relatorio,
a busca agregada pula quem falhou na ultima rodada; a fonte volta sozinha
quando uma rodada seguinte passar.

Busca, detalhe e capitulos de uma fonte especifica continuam liberados: quem
ja tem uma obra salva daquela fonte ainda tenta ler.

Relatorio ausente, ilegivel ou velho demais vale como "todas saudaveis": a
rotina parada nao pode tirar fontes do ar para sempre.
"""

import json
import logging
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

logger = logging.getLogger(__name__)

MAX_REPORT_AGE = timedelta(hours=36)


class SourceHealth:
    def __init__(self, path: Path | None, max_age: timedelta = MAX_REPORT_AGE) -> None:
        self.path = path
        self.max_age = max_age
        self._mtime: float | None = None
        self._failing: frozenset[str] = frozenset()
        self._generated_at: datetime | None = None

    def _reload(self) -> None:
        if self.path is None:
            return
        try:
            mtime = self.path.stat().st_mtime
        except OSError:
            self._mtime, self._failing, self._generated_at = None, frozenset(), None
            return
        if mtime == self._mtime:
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            generated = datetime.fromisoformat(data["generated_at"])
            failing = frozenset(s["source"] for s in data["sources"] if not s.get("ok"))
        except (OSError, ValueError, KeyError, TypeError):
            logger.warning("Relatorio de saude ilegivel em %s; ignorando", self.path)
            failing, generated = frozenset(), None
        self._mtime, self._failing, self._generated_at = mtime, failing, generated

    def failing(self, now: datetime | None = None) -> frozenset[str]:
        """Fontes que falharam na ultima rodada, se o relatorio ainda vale."""
        self._reload()
        if self._generated_at is None:
            return frozenset()
        now = now or datetime.now(UTC)
        if now - self._generated_at > self.max_age:
            return frozenset()
        return self._failing


def _default_path() -> Path | None:
    raw = os.getenv("HIRAKU_HEALTH_FILE")
    return Path(raw) if raw else None


source_health = SourceHealth(_default_path())
