(() => {
  const budzet = document.querySelector("[data-pozostalo]");
  const pozostalo = Number(budzet?.dataset.pozostalo || 0);
  const suma = document.getElementById("suma-zaznaczonych");
  const ostrzezenie = document.getElementById("ostrzezenie-budzetu");
  const zl = new Intl.NumberFormat("pl-PL", { style: "currency", currency: "PLN" });
  const pola = () => [...document.querySelectorAll('input[name="wnioski"]')];

  function przelicz() {
    const razem = pola().filter((pole) => pole.checked).reduce((wartosc, pole) =>
      wartosc + Number(pole.dataset.koszt || 0), 0);
    if (suma) suma.textContent = zl.format(razem);
    if (ostrzezenie) ostrzezenie.hidden = razem <= pozostalo;
  }

  document.addEventListener("change", (zdarzenie) => {
    if (zdarzenie.target.id === "zaznacz-wszystkie") {
      pola().forEach((pole) => { pole.checked = zdarzenie.target.checked; });
    }
    przelicz();
  });
  przelicz();
})();
