(() => {
  function pokazBrakPolaczenia(zdarzenie) {
    const element = zdarzenie.detail && zdarzenie.detail.elt;
    const stan = element && element.closest("[data-stan-wniosku]");
    const komunikat = stan && stan.querySelector(".brak-polaczenia");
    if (komunikat) komunikat.hidden = false;
  }

  document.body.addEventListener("htmx:sendError", pokazBrakPolaczenia);
  document.body.addEventListener("htmx:responseError", pokazBrakPolaczenia);
})();
