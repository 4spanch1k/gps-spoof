// Нажатие: держим эффект чуть дольше самого клика, чтобы его было видно и на телефоне.
for (const button of document.querySelectorAll("a.pill")) {
  button.addEventListener("click", () => {
    button.classList.add("pressed");
    setTimeout(() => { button.classList.remove("pressed"); button.blur(); }, 550);
  });
}
