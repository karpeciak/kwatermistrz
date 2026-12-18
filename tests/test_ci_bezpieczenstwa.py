import re
from pathlib import Path

KATALOG = Path(__file__).parents[1]
WORKFLOW = (KATALOG / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")


def test_skany_bezpieczenstwa_uruchamiaja_sie_dla_pull_requestow():
    assert "pull_request:" in WORKFLOW
    assert "pull_request_target" not in WORKFLOW
    assert "dependency-audit:" in WORKFLOW
    assert "secret-scan:" in WORKFLOW


def test_skany_blokuja_kazde_znalezisko():
    assert "python -m pip_audit --local --skip-editable" in WORKFLOW
    assert "gitleaks/gitleaks-action@" in WORKFLOW
    assert "continue-on-error" not in WORKFLOW
    assert "|| true" not in WORKFLOW
    assert 'GITLEAKS_ENABLE_UPLOAD_ARTIFACT: "false"' in WORKFLOW


def test_akcje_sa_przypiete_do_pelnych_sha():
    odwolania = re.findall(r"uses:\s+([^\s#]+)", WORKFLOW)
    assert odwolania
    for odwolanie in odwolania:
        _, _, wersja = odwolanie.partition("@")
        assert re.fullmatch(r"[0-9a-f]{40}", wersja), odwolanie


def test_wyjatek_gitleaks_jest_waski_i_udokumentowany():
    konfiguracja = (KATALOG / ".gitleaks.toml").read_text(encoding="utf-8")
    assert 'targetRules = ["generic-api-key"]' in konfiguracja
    assert "wniosek-abc-123" in konfiguracja
    assert r"tests/test_api\.py" in konfiguracja
    assert "path = ['''.*''']" not in konfiguracja
