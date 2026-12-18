from pathlib import Path

from fastapi.testclient import TestClient
from pomoc_sesji import zaloguj_z_csrf

from kwatermistrz.api.main import (
    POLITYKA_CSP,
    POLITYKA_CSP_DOKUMENTACJI,
    app,
    get_broker,
)

KATALOG_PROJEKTU = Path(__file__).parents[1]


def klient(base_url: str, broker):
    app.dependency_overrides[get_broker] = lambda: broker
    return TestClient(app, base_url=base_url, follow_redirects=False)


def test_naglowki_ochronne_sa_dodawane_do_api_i_bledow(broker):
    with klient("http://testserver", broker) as c:
        for sciezka in ("/health", "/nie-istnieje"):
            odpowiedz = c.get(sciezka)
            assert odpowiedz.headers["content-security-policy"] == POLITYKA_CSP
            assert odpowiedz.headers["x-content-type-options"] == "nosniff"
            assert odpowiedz.headers["referrer-policy"] == "no-referrer"
            assert "strict-transport-security" not in odpowiedz.headers
    app.dependency_overrides.clear()


def test_hsts_jest_wysylany_wylacznie_przez_https(broker):
    with klient("https://testserver", broker) as c:
        odpowiedz = c.get("/health")
        assert odpowiedz.headers["strict-transport-security"] == "max-age=31536000"
    app.dependency_overrides.clear()


def test_interfejs_ma_restrykcyjna_polityke_csp(broker):
    with klient("https://testserver", broker) as c:
        odpowiedz = c.get("/app/logowanie")
        assert odpowiedz.headers["content-security-policy"] == POLITYKA_CSP
        assert "'unsafe-inline'" not in odpowiedz.headers["content-security-policy"]
    app.dependency_overrides.clear()


def test_dokumentacja_ma_ograniczony_wyjatek_dla_skryptu_swaggera(broker):
    with klient("https://testserver", broker) as c:
        zaloguj_z_csrf(c, "DEMO-ADMIN")
        odpowiedz = c.get("/docs")
        assert odpowiedz.status_code == 200
        assert odpowiedz.headers["content-security-policy"] == POLITYKA_CSP_DOKUMENTACJI
        assert "https://cdn.jsdelivr.net" in odpowiedz.headers["content-security-policy"]
    app.dependency_overrides.clear()


def test_blad_odswiezania_statusu_nie_wymaga_inline_javascript():
    szablony = KATALOG_PROJEKTU / "src" / "kwatermistrz" / "web" / "szablony"
    fragment = (szablony / "_stan_wniosku.html").read_text(encoding="utf-8")
    strona = (szablony / "wniosek.html").read_text(encoding="utf-8")
    skrypt = (KATALOG_PROJEKTU / "src" / "kwatermistrz" / "web" / "statyczne" / "stan_wniosku.js").read_text(
        encoding="utf-8"
    )

    assert "data-stan-wniosku" in fragment
    assert "hx-on" not in fragment
    assert '<script src="/statyczne/stan_wniosku.js" defer></script>' in strona
    assert 'addEventListener("htmx:sendError"' in skrypt
    assert 'addEventListener("htmx:responseError"' in skrypt
