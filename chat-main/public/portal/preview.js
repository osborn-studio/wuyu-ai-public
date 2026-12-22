(() => {
  "use strict";
  const tabs = Array.from(document.querySelectorAll("[data-sheet-tab]"));
  const panels = Array.from(document.querySelectorAll("[data-sheet-panel]"));
  tabs.forEach((tab) => {
    tab.addEventListener("click", () => {
      tabs.forEach((item) => item.classList.toggle("active", item === tab));
      panels.forEach((panel) => { panel.hidden = panel.dataset.sheetPanel !== tab.dataset.sheetTab; });
    });
  });
})();
