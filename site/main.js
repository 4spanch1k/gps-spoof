// Ссылки на сборки из открытого репозитория с выпусками. null: для этой системы показывается «скоро».
const DOWNLOADS = {
  macOS: "https://github.com/4spanch1k/gps-spoof-app/releases/download/v0.1.0/GPS-Spoof-0.1.0-mac-arm64.dmg",
  Windows: null,
};

const CITIES = [
  { name: "Алматы", lat: 43.238949, lon: 76.889709 },
  { name: "Астана", lat: 51.169392, lon: 71.449074 },
  { name: "Москва", lat: 55.755826, lon: 37.6173 },
  { name: "Стамбул", lat: 41.00824, lon: 28.978359 },
  { name: "Дубай", lat: 25.204849, lon: 55.270783 },
];

const $ = (selector) => document.querySelector(selector);
const calm = window.matchMedia("(prefers-reduced-motion: reduce)").matches;

if (Object.values(DOWNLOADS).some(Boolean)) {
  $("#downloads").replaceChildren(...Object.entries(DOWNLOADS).map(([system, url]) => {
    const button = document.createElement(url ? "a" : "span");
    button.className = url ? "pill pill-light" : "pill pill-glass";
    if (url) button.href = url;
    else button.setAttribute("aria-disabled", "true");
    const arrow = document.createElement("span");
    arrow.className = "arrow";
    arrow.setAttribute("aria-hidden", "true");
    arrow.textContent = "↓";
    if (url) button.append(`Скачать для ${system} `, arrow);
    else button.textContent = `${system}: скоро`;
    return button;
  }));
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
