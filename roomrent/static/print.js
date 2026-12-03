"use strict";

document.querySelector("#print-page").addEventListener("click", async () => {
  await document.fonts.ready;
  window.print();
});
