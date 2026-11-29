// «Расшифровка» текста: символы мешаются и по очереди встают на место слева направо.
// Эффект перенесён на чистый JavaScript из компонента Decrypt Text (Motiq,
// https://motiq.dev/components/decrypt-text), лицензия MIT.
window.decrypt = (element, options = {}) => {
  const { pool = "#%&@$?!*+=/{}[]<>~^", speed = 45, stagger = 55, startDelay = 350, jitter = 120, hover = true } = options;
  const calm = window.matchMedia("(prefers-reduced-motion: reduce)");
  const SPREAD = 35, FLASH = 420, COOLDOWN = 1500;
  let frame = 0, finish = 0, running = false, startedAt = -Infinity;

  const span = (className, text) => {
    const node = document.createElement("span");
    node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  };

  // Разбиваем на слова и буквы, сохраняя переносы и вложенные теги.
  function wrap(node) {
    if (node.nodeType === Node.TEXT_NODE) {
      return node.textContent.split(/(\s+)/).filter(Boolean).map((part) => {
        if (/^\s+$/.test(part)) return document.createTextNode(part);
        const word = span("dx-word");
        for (const char of part) {
          const cell = span("dx-char", char);
          cell.dataset.char = char;
          word.append(cell);
        }
        return word;
      });
    }
    const copy = node.cloneNode(false);
    node.childNodes.forEach((child) => copy.append(...wrap(child)));
    return [copy];
  }

  const plain = (node) =>
    node.nodeName === "BR" ? " " : node.nodeType === Node.TEXT_NODE ? node.textContent : [...node.childNodes].map(plain).join("");

  // Настоящий текст остаётся для экранных дикторов, анимируется только видимая копия.
  function build() {
    const visible = span("");
    visible.setAttribute("aria-hidden", "true");
    const text = plain(element).replace(/\s+/g, " ").trim();
    element.childNodes.forEach((child) => visible.append(...wrap(child)));
    element.replaceChildren(span("sr-only", text), visible);
  }

  function settle() {
    for (const cell of element.querySelectorAll(".dx-char")) {
      cell.textContent = cell.dataset.char;
      cell.removeAttribute("data-state");
      cell.removeAttribute("style");
    }
  }

  function play() {
    cancelAnimationFrame(frame);
    clearTimeout(finish);
    settle();
    if (calm.matches) return;
    const cells = [...element.querySelectorAll(".dx-char")];
    // ширина буквы фиксируется на время анимации, чтобы строка не прыгала
    const widths = cells.map((cell) => cell.getBoundingClientRect().width);
    const pick = () => pool[Math.floor(Math.random() * pool.length)];
    const queue = cells.map((cell, index) => {
      cell.style.width = `${widths[index]}px`;
      cell.dataset.state = "scramble";
      cell.textContent = pick();
      return { cell, lockAt: startDelay + index * stagger + (Math.random() * 2 - 1) * jitter, nextAt: 0 };
    });
    const begin = (startedAt = performance.now());
    running = true;
    let left = queue.length;
    const step = () => {
      const now = performance.now() - begin;
      for (const item of queue) {
        if (item.done) continue;
        if (now >= item.lockAt) {
          item.cell.textContent = item.cell.dataset.char;
          item.cell.dataset.state = "lock";
          item.done = true;
          left -= 1;
        } else if (now >= item.nextAt) {
          item.cell.textContent = pick();
          item.nextAt = now + speed + Math.random() * SPREAD;
        }
      }
      if (left > 0) {
        frame = requestAnimationFrame(step);
        return;
      }
      running = false;
      finish = setTimeout(settle, FLASH);
    };
    frame = requestAnimationFrame(step);
  }

  build();
  if (hover) {
    element.addEventListener("pointerenter", () => {
      if (!running && performance.now() - startedAt > COOLDOWN) play();
    });
  }

  return { play };
};
