// Баннер в виде ASCII-мозаики на Canvas2D по рецепту «Mossaic» (21st.dev/community/ascii).
// Чтобы вернуть обычную картинку, уберите подключение этого файла из index.html.
(() => {
  const art = document.querySelector(".banner-art");
  if (!art) return;

  const PARAMS = {
    cellSize: 3, glyphs: "░▒▓█", coverage: 100, invert: false,
    bgOpacity: 94, bgBlur: 0,
    brightness: -71, contrast: 100, saturation: 100, grayscale: 0,
    tint: "#ff7e4f", tintOpacity: 63, overlayBlend: "overlay",
    // интенсивность эффектов 0–100
    fx: { scanLines: 28, vignette: 70, bloom: 60, chromatic: 40, filmGrain: 14, glitch: 11, halftone: 22, pixelate: 0, filmDust: 61 },
  };

  const canvas = document.createElement("canvas");
  canvas.setAttribute("aria-hidden", "true");

  const layer = (w, h) => {
    const element = document.createElement("canvas");
    element.width = Math.max(1, Math.round(w));
    element.height = Math.max(1, Math.round(h));
    return element;
  };
  const clamp = (v) => (v < 0 ? 0 : v > 255 ? 255 : v);

  // повторяемый генератор: зерно и пыль не «прыгают» при перерисовке
  function random(seed) {
    let a = seed >>> 0;
    return () => {
      a = (a + 0x6d2b79f5) | 0;
      let t = Math.imul(a ^ (a >>> 15), 1 | a);
      t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
      return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
    };
  }

  const load = (src) => new Promise((resolve, reject) => {
    const image = new Image();
    image.onload = () => resolve(image);
    image.onerror = reject;
    image.src = src;
  });

  // тот же кадр, что даёт background-size: cover по центру
  function cover(context, image, w, h, dw = w, dh = h) {
    const scale = Math.max(w / image.width, h / image.height);
    const sw = w / scale, sh = h / scale;
    context.drawImage(image, (image.width - sw) / 2, (image.height - sh) / 2, sw, sh, 0, 0, dw, dh);
  }

  /* 1–3. Подложка и символы по ячейкам */
  function mosaic(context, image, w, h) {
    context.fillStyle = "#000";
    context.fillRect(0, 0, w, h);
    context.globalAlpha = PARAMS.bgOpacity / 100;
    cover(context, image, w, h);
    context.globalAlpha = 1;

    const size = PARAMS.cellSize;
    const columns = Math.ceil(w / size), rows = Math.ceil(h / size);
    const small = layer(columns, rows);
    const reader = small.getContext("2d", { willReadFrequently: true });
    reader.imageSmoothingQuality = "high";
    cover(reader, image, w, h, w / size, h / size);   // каждый пиксель — средний цвет ячейки
    const data = reader.getImageData(0, 0, columns, rows).data;

    const pick = random(7);
    context.font = `${size * 1.15}px ui-monospace, Menlo, Consolas, monospace`;
    context.textBaseline = "top";
    for (let y = 0; y < rows; y += 1) {
      for (let x = 0; x < columns; x += 1) {
        if (pick() * 100 >= PARAMS.coverage) continue;
        const i = (y * columns + x) * 4;
        const r = data[i], g = data[i + 1], b = data[i + 2];
        let light = (0.299 * r + 0.587 * g + 0.114 * b) / 255;
        if (PARAMS.invert) light = 1 - light;
        const glyph = PARAMS.glyphs[Math.min(PARAMS.glyphs.length - 1, (light * PARAMS.glyphs.length) | 0)];
        const gain = 0.75 + light * 0.75;  // светлые ячейки ярче тёмных, чтобы узор читался
        context.fillStyle = `rgb(${clamp(r * gain) | 0} ${clamp(g * gain) | 0} ${clamp(b * gain) | 0})`;
        context.fillText(glyph, x * size, y * size);
      }
    }
  }

  /* 4. Коррекция цвета и тинт */
  function grade(context, w, h) {
    const frame = context.getImageData(0, 0, context.canvas.width, context.canvas.height);
    const d = frame.data;
    const brightness = Number(art.dataset.brightness ?? PARAMS.brightness);
    const contrast = PARAMS.contrast / 100, saturation = PARAMS.saturation / 100, gray = PARAMS.grayscale / 100;
    for (let i = 0; i < d.length; i += 4) {
      let r = (d[i] + brightness - 128) * contrast + 128;
      let g = (d[i + 1] + brightness - 128) * contrast + 128;
      let b = (d[i + 2] + brightness - 128) * contrast + 128;
      const l = 0.299 * r + 0.587 * g + 0.114 * b;
      const keep = saturation * (1 - gray);
      d[i] = l + (r - l) * keep;
      d[i + 1] = l + (g - l) * keep;
      d[i + 2] = l + (b - l) * keep;
    }
    context.putImageData(frame, 0, 0);
    context.save();
    context.globalCompositeOperation = PARAMS.overlayBlend;
    context.globalAlpha = PARAMS.tintOpacity / 100;
    context.fillStyle = PARAMS.tint;
    context.fillRect(0, 0, w, h);
    context.restore();
  }

  /* 5. Пост-эффекты */
  function effects(context, w, h, ratio) {
    const fx = Object.fromEntries(Object.entries(PARAMS.fx).map(([k, v]) => [k, v / 100]));
    const rng = random(41);
    const snapshot = () => {
      const copy = layer(context.canvas.width, context.canvas.height);
      copy.getContext("2d").drawImage(context.canvas, 0, 0);
      return copy;
    };

    if (fx.scanLines) {
      context.fillStyle = `rgb(0 0 0 / ${fx.scanLines * 0.8})`;
      for (let y = 0; y < h; y += 3) context.fillRect(0, y, w, 1);
    }

    if (fx.vignette) {
      const shade = context.createRadialGradient(w / 2, h / 2, Math.min(w, h) * 0.28, w / 2, h / 2, Math.hypot(w, h) * 0.56);
      shade.addColorStop(0, "rgb(0 0 0 / 0)");
      shade.addColorStop(1, `rgb(0 0 0 / ${fx.vignette})`);
      context.fillStyle = shade;
      context.fillRect(0, 0, w, h);
    }

    if (fx.bloom) {
      // размытие через уменьшение и растяжение: работает во всех браузерах
      const glow = layer(w / 14, h / 14);
      glow.getContext("2d").drawImage(context.canvas, 0, 0, glow.width, glow.height);
      context.save();
      context.globalCompositeOperation = "screen";
      context.globalAlpha = fx.bloom * 0.75;
      context.imageSmoothingQuality = "high";
      context.drawImage(glow, 0, 0, w, h);
      context.restore();
    }

    if (fx.chromatic || fx.filmGrain) {
      const { width, height } = context.canvas;
      const source = context.getImageData(0, 0, width, height);
      const result = context.createImageData(width, height);
      const s = source.data, o = result.data;
      const shift = Math.round(fx.chromatic * 6 * ratio);
      const grain = fx.filmGrain * 110;
      for (let y = 0; y < height; y += 1) {
        const row = y * width;
        for (let x = 0; x < width; x += 1) {
          const i = (row + x) * 4;
          const left = (row + Math.max(0, x - shift)) * 4, right = (row + Math.min(width - 1, x + shift)) * 4;
          const noise = (rng() - 0.5) * grain;
          o[i] = s[left] + noise;
          o[i + 1] = s[i + 1] + noise;
          o[i + 2] = s[right + 2] + noise;
          o[i + 3] = 255;
        }
      }
      context.putImageData(result, 0, 0);
    }

    if (fx.glitch) {
      const copy = snapshot();
      for (let n = Math.round(fx.glitch * 60); n > 0; n -= 1) {
        const y = rng() * h, band = 2 + rng() * 10, offset = (rng() - 0.5) * fx.glitch * 260;
        context.drawImage(copy, 0, y * ratio, copy.width, band * ratio, offset, y, w, band);
      }
    }

    if (fx.halftone) {
      const tile = layer(6 * ratio, 6 * ratio);
      const dot = tile.getContext("2d");
      dot.fillStyle = "#000";
      dot.beginPath();
      dot.arc(3 * ratio, 3 * ratio, 1.8 * ratio, 0, Math.PI * 2);
      dot.fill();
      context.save();
      context.setTransform(1, 0, 0, 1, 0, 0);
      context.globalAlpha = fx.halftone;
      context.fillStyle = context.createPattern(tile, "repeat");
      context.fillRect(0, 0, context.canvas.width, context.canvas.height);
      context.restore();
    }

    if (fx.pixelate) {
      const block = 1 + fx.pixelate * 20;
      const tiny = layer(w / block, h / block);
      tiny.getContext("2d").drawImage(context.canvas, 0, 0, tiny.width, tiny.height);
      context.save();
      context.imageSmoothingEnabled = false;
      context.drawImage(tiny, 0, 0, w, h);
      context.restore();
    }

    if (fx.filmDust) {
      for (let n = Math.round(fx.filmDust * 220); n > 0; n -= 1) {
        context.fillStyle = rng() > 0.35 ? `rgb(255 232 210 / ${0.15 + rng() * 0.55})` : `rgb(0 0 0 / ${0.3 + rng() * 0.5})`;
        context.beginPath();
        context.ellipse(rng() * w, rng() * h, 0.4 + rng() * rng() * 2.4, 0.4 + rng() * 1.2, rng() * Math.PI, 0, Math.PI * 2);
        context.fill();
      }
      context.lineWidth = 0.6;
      for (let n = Math.round(fx.filmDust * 7); n > 0; n -= 1) {
        const x = rng() * w, y = rng() * h * 0.7;
        context.strokeStyle = `rgb(255 232 210 / ${0.12 + rng() * 0.2})`;
        context.beginPath();
        context.moveTo(x, y);
        context.quadraticCurveTo(x + (rng() - 0.5) * 14, y + 40, x + (rng() - 0.5) * 8, y + 40 + rng() * h * 0.3);
        context.stroke();
      }
    }
  }

  function render(image) {
    const w = art.clientWidth, h = art.clientHeight;
    const ratio = Math.min(window.devicePixelRatio || 1, 1.5);
    canvas.width = Math.round(w * ratio);
    canvas.height = Math.round(h * ratio);
    const context = canvas.getContext("2d", { willReadFrequently: true });
    context.setTransform(ratio, 0, 0, ratio, 0, 0);
    mosaic(context, image, w, h);
    grade(context, w, h);
    effects(context, w, h, ratio);
  }

  // другая страница может задать свои картинки: data-src и data-fallback
  load(art.dataset.src || "img/hero.jpg")
    .catch(() => load(art.dataset.fallback || "img/desert.jpg"))
    .then((image) => {
      render(image);
      art.append(canvas);
      art.parentElement.classList.add("has-ascii");
      art.classList.add("is-ascii");
      let width = art.clientWidth, timer = 0;
      new ResizeObserver(() => {
        if (art.clientWidth === width) return;
        clearTimeout(timer);
        timer = setTimeout(() => { width = art.clientWidth; render(image); }, 200);
      }).observe(art);
    })
    .catch(() => {});  // не получилось: остаётся обычная картинка из CSS
})();
