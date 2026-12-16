"""S22IT1S0P2-176: konta logowania – skróty haseł, konta startowe, reset."""

import pytest
from sqlalchemy import func, inspect, select

from kwatermistrz.db import engine, sesja
from kwatermistrz.konta import (
    MIN_DLUGOSC_HASLA,
    generuj_haslo,
    haszuj_haslo,
    main,
    resetuj_hasla,
    sprawdz_haslo,
    zaloz_konta_startowe,
)
from kwatermistrz.models import Konto, Zolnierz


def test_migracja_tworzy_tabele_kont():
    kolumny = {k["name"] for k in inspect(engine).get_columns("konto")}
    assert {"login", "skrot_hasla", "wymaga_zmiany_hasla", "aktywne", "nieudane_proby", "wersja_sesji"} <= kolumny
    assert not {"haslo", "password"} & kolumny


def test_haslo_startowe_jest_losowe_i_zlozone():
    hasla = {generuj_haslo() for _ in range(20)}
    assert len(hasla) == 20
    for h in hasla:
        assert len(h) >= MIN_DLUGOSC_HASLA
        assert any(z.islower() for z in h) and any(z.isupper() for z in h)
        assert any(z.isdigit() for z in h) and any(not z.isalnum() for z in h)


def test_skrot_argon2id_weryfikuje_tylko_poprawne_haslo():
    skrot = haszuj_haslo("poprawne-haslo-123")
    assert skrot.startswith("$argon2id$")
    assert "poprawne-haslo-123" not in skrot
    assert sprawdz_haslo(skrot, "poprawne-haslo-123")
    assert not sprawdz_haslo(skrot, "bledne-haslo-1234")
    assert not sprawdz_haslo("to-nie-jest-skrot", "poprawne-haslo-123")


def test_za_krotkie_haslo_jest_odrzucane():
    with pytest.raises(ValueError):
        haszuj_haslo("krotkie")


def test_konta_startowe_dla_kazdego_zolnierza_i_kazdej_roli():
    with sesja() as s:
        hasla = zaloz_konta_startowe(s, "ADMIN")
        liczba_zolnierzy = s.scalar(select(func.count()).select_from(Zolnierz))
        assert len(hasla) == liczba_zolnierzy
        role = {h.login: h.rola for h in hasla}
        assert role["ZOL-003"] == "wnioskodawca"
        assert "przełożony" in role["ZOL-001"]
        assert "zastępca przełożonego" in role["ZOL-002"]
        assert role["DEMO-KWATERMISTRZ"] == "kwatermistrz"
        assert role["DEMO-EWIDENCJA"] == "ewidencja_osobowa"
        for h in hasla:
            konto = s.get(Konto, h.login)
            assert konto.login == h.login
            assert konto.wymaga_zmiany_hasla and konto.aktywne
            assert konto.id_tworzacego == "ADMIN"
            assert sprawdz_haslo(konto.skrot_hasla, h.haslo)
            assert h.haslo not in konto.skrot_hasla
            assert h.haslo not in repr(h)


def test_ponowne_uruchomienie_nie_zmienia_istniejacych_kont():
    with sesja() as s:
        zaloz_konta_startowe(s)
        skrot = s.get(Konto, "ZOL-003").skrot_hasla
        assert zaloz_konta_startowe(s) == []
        assert s.get(Konto, "ZOL-003").skrot_hasla == skrot


def test_reset_nadaje_nowe_haslo_i_uniewaznia_sesje():
    with sesja() as s:
        stare = {h.login: h.haslo for h in zaloz_konta_startowe(s)}
        konto = s.get(Konto, "ZOL-003")
        konto.wymaga_zmiany_hasla, konto.nieudane_proby, wersja = False, 4, konto.wersja_sesji
        (nowe,) = resetuj_hasla(s, ["ZOL-003"])
        assert nowe.haslo != stare["ZOL-003"]
        assert sprawdz_haslo(konto.skrot_hasla, nowe.haslo)
        assert not sprawdz_haslo(konto.skrot_hasla, stare["ZOL-003"])
        assert konto.wymaga_zmiany_hasla and konto.nieudane_proby == 0
        assert konto.wersja_sesji == wersja + 1


def test_reset_nieznanego_loginu():
    with sesja() as s, pytest.raises(ValueError):
        resetuj_hasla(s, ["ZOL-999"])


def test_polecenie_wypisuje_hasla_tylko_na_wyjscie(capsys, caplog):
    assert main(["startowe"]) == 0
    wyjscie = capsys.readouterr().out
    with sesja() as s:
        konta = s.scalars(select(Konto)).all()
    assert konta and all(k.login in wyjscie for k in konta)
    assert "JEDEN raz" in wyjscie
    assert all(k.skrot_hasla not in wyjscie for k in konta)
    assert "$argon2" not in caplog.text
    assert main(["startowe"]) == 0
    assert "Brak nowych kont" in capsys.readouterr().out
