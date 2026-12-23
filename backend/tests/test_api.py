from fastapi.testclient import TestClient

from app.main import app


def test_health_endpoint() -> None:
    client = TestClient(app)
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_sources_endpoint_lists_sources_without_mangadex() -> None:
    client = TestClient(app)
    response = client.get("/sources")
    assert response.status_code == 200
    sources = response.json()
    ids = [source["id"] for source in sources]
    assert "mangalivre" in ids
    assert "mangadex" not in ids


def test_source_not_found_maps_to_404(monkeypatch):
    from app.sources.base import SourceNotFoundError
    from app.sources.dropescan import DropeScanSource

    async def missing(self, manga_source_id):
        raise SourceNotFoundError("nao existe")

    monkeypatch.setattr(DropeScanSource, "detail", missing)
    with TestClient(app) as test_client:
        response = test_client.get("/manga/dropescan/x")
        assert response.status_code == 404
        assert response.json() == {"detail": "nao existe"}


def test_upstream_404_on_chapters_and_pages_is_404_not_502(monkeypatch):
    import httpx

    from app.sources.mangaflix import MangaFlixSource

    def upstream_404():
        request = httpx.Request("GET", "https://api.mangaflix.net/v1/x")
        response = httpx.Response(404, request=request)
        return httpx.HTTPStatusError("404", request=request, response=response)

    async def chapters(self, manga_source_id, language="pt-br"):
        raise upstream_404()

    async def pages(self, chapter_source_id, data_saver=False):
        raise upstream_404()

    monkeypatch.setattr(MangaFlixSource, "chapters", chapters)
    monkeypatch.setattr(MangaFlixSource, "pages", pages)
    with TestClient(app) as test_client:
        assert test_client.get("/manga/mangaflix/x/chapters").status_code == 404
        assert test_client.get("/chapters/mangaflix/x/pages").status_code == 404


def test_fonte_que_responde_html_vira_502_com_cors(monkeypatch):
    import json

    from app.sources.mangaflix import MangaFlixSource

    async def search(self, query, limit=10):
        return json.loads("<html>manutencao</html>")

    monkeypatch.setattr(MangaFlixSource, "search", search)
    with TestClient(app) as test_client:
        response = test_client.get(
            "/manga/search",
            params={"q": "abc", "source": "mangaflix"},
            headers={"Origin": "https://localhost"},
        )
    assert response.status_code == 502
    # Um 500 sairia sem este cabecalho, e o app leria como "sem conexao".
    assert response.headers["access-control-allow-origin"] == "https://localhost"


def test_cdn_lenta_nao_segura_as_imagens_das_outras_fontes(monkeypatch):
    import asyncio

    import httpx

    import app.api.routes as routes

    monkeypatch.setattr(routes, "_image_slots", asyncio.Semaphore(routes.MAX_PARALLEL_IMAGES))
    monkeypatch.setattr(routes, "_site_slots", {})

    async def scenario():
        liberar = asyncio.Event()

        async def fetch(url, client):
            if "dropescan" in url:
                await liberar.wait()
            return b"x", "image/webp"

        monkeypatch.setattr(routes, "fetch_image", fetch)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            lentas = [
                asyncio.create_task(
                    client.get("/image", params={"url": f"https://bucket-1.dropescan.com/{i}.webp"})
                )
                for i in range(30)
            ]
            await asyncio.sleep(0.05)
            rapida = await asyncio.wait_for(
                client.get("/image", params={"url": "https://mangalivre.to/capa.webp"}), 2
            )
            liberar.set()
            return rapida, await asyncio.gather(*lentas)

    rapida, lentas = asyncio.run(scenario())
    assert rapida.status_code == 200
    assert [r.status_code for r in lentas] == [200] * 30


def test_vagas_por_site_nao_crescem_com_a_url_pedida(monkeypatch):
    import app.api.routes as routes

    monkeypatch.setattr(routes, "_site_slots", {})
    for i in range(20):
        routes._site_slot(f"https://cdn{i}.mangalivre.to/a.webp")
        routes._site_slot(f"https://qualquer{i}.example.com/a.webp")
    assert set(routes._site_slots) == {"mangalivre.to", ""}
