// Ссылки на сборки. Пока обе null, вместо кнопок скачивания показывается «скоро».
const DOWNLOADS = { macOS: null, Windows: null };

const CITIES = [
  { name: "Алматы", lat: 43.238949, lon: 76.889709 },
  { name: "Астана", lat: 51.169392, lon: 71.449074 },
  { name: "Москва", lat: 55.755826, lon: 37.6173 },
  { name: "Стамбул", lat: 41.00824, lon: 28.978359 },
  { name: "Дубай", lat: 25.204849, lon: 55.270783 },
];

const $ = (selector) => document.querySelector(selector);
const calm = window.matchMedia("(prefers-reduced-motion: reduce)").matches;

const ready = Object.entries(DOWNLOADS).filter(([, url]) => url);
if (ready.length) {
  $("#downloads").replaceChildren(...ready.map(([system, url]) => {
    const link = document.createElement("a");
    link.className = "pill pill-light";
    link.href = url;
    const arrow = document.createElement("span");
    arrow.className = "arrow";
    arrow.setAttribute("aria-hidden", "true");
    arrow.textContent = "↓";
    link.append(`Скачать для ${system} `, arrow);
    return link;
  }));
}

// Нажатие: держим эффект чуть дольше самого клика, чтобы его было видно и на телефоне.
for (const button of document.querySelectorAll("a.pill")) {
  button.addEventListener("click", () => {
    button.classList.add("pressed");
    setTimeout(() => { button.classList.remove("pressed"); button.blur(); }, 550);
  });
}

// Расшифровка названия на баннере при открытии. Ширины букв измеряем уже с нужным шрифтом.
const title = window.decrypt($(".banner h1"), { stagger: 80, startDelay: 250 });
document.fonts.ready.then(title.play);

// Демо-карта: только показывает, как выглядит выбор точки.
if (window.L) {
  const start = CITIES[0];
  // колесо мыши не перехватываем, чтобы страница спокойно прокручивалась
  const map = L.map("demo-map", { scrollWheelZoom: false, worldCopyJump: true }).setView([start.lat, start.lon], 11);
  L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", { maxZoom: 19, attribution: "© OpenStreetMap" }).addTo(map);
  const pin = L.marker([start.lat, start.lon], {
    icon: L.divIcon({ className: "", html: '<div class="pin"></div>', iconSize: [22, 22] }),
    keyboard: false,
  }).addTo(map);

  const chips = CITIES.map((city) => {
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = city.name;
    button.setAttribute("aria-pressed", String(city === start));
    button.addEventListener("click", () => {
      move(city.lat, city.lon, button);
      map.flyTo([city.lat, city.lon], 11, { animate: !calm, duration: 1.2 });
    });
    $("#demo-chips").append(button);
    return button;
  });

  function move(lat, lon, active) {
    pin.setLatLng([lat, lon]);
    $("#demo-coords").textContent = `${lat.toFixed(5)}, ${lon.toFixed(5)}`;
    chips.forEach((chip) => chip.setAttribute("aria-pressed", String(chip === active)));
  }

  map.on("click", ({ latlng }) => {
    const wrapped = latlng.wrap();
    move(wrapped.lat, wrapped.lng);
  });
} else {
  $("#demo").hidden = true;
}
