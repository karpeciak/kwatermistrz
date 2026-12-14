(() => {
  const formularz = document.getElementById("formularz-wniosku");
  if (!formularz) return;

  const pole = (nazwa) => formularz.elements[nazwa];
  const mapowanie = [
    ["cel_wyjazdu", "cel"],
    ["miejsce_docelowe", "miejsce"],
    ["data_wyjazdu", "od"],
    ["data_powrotu", "do"],
  ];
  const poczatkowy = pole("id_przedsiewziecia").selectedOptions[0];
  for (const [nazwa, klucz] of mapowanie) {
    if (poczatkowy?.value && pole(nazwa).value === poczatkowy.dataset[klucz]) {
      pole(nazwa).dataset.automatyczna = pole(nazwa).value;
    }
  }

  pole("id_przedsiewziecia").addEventListener("change", (zdarzenie) => {
    const opcja = zdarzenie.target.selectedOptions[0];
    if (!opcja || !opcja.value) return;
    for (const [nazwa, klucz] of mapowanie) {
      if (!pole(nazwa).value || pole(nazwa).value === pole(nazwa).dataset.automatyczna) {
        pole(nazwa).value = opcja.dataset[klucz];
        pole(nazwa).dataset.automatyczna = opcja.dataset[klucz];
      }
    }
    pole("data_powrotu").min = pole("data_wyjazdu").value;
  });

  pole("data_wyjazdu").addEventListener("change", () => {
    pole("data_powrotu").min = pole("data_wyjazdu").value;
  });
  const ustawPojazd = () => {
    const prywatny = pole("srodek_transportu").value === "samochód prywatny";
    document.getElementById("dane-pojazdu").hidden = !prywatny;
    pole("nr_rejestracyjny").required = prywatny;
    pole("pojemnosc_silnika").required = prywatny;
  };
  pole("srodek_transportu").addEventListener("change", ustawPojazd);
  pole("data_powrotu").min = pole("data_wyjazdu").value;
  ustawPojazd();

  document.querySelector(".potwierdz-rezygnacje")?.addEventListener("submit", (zdarzenie) => {
    if (!window.confirm("Usunąć zapisaną wersję roboczą i zacząć od nowa?")) zdarzenie.preventDefault();
  });
})();
