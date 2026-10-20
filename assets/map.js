(() => {
  const root = document.documentElement;
  const list = document.getElementById("bands");
  if (!list || !window.catalogue) return;

  const script = document.currentScript;
  const CDN = "https://cdnjs.cloudflare.com/ajax/libs/";
  const assets = [
    ["css", `${CDN}leaflet/1.9.4/leaflet.min.css`, "sha512-h9FcoyWjHcOcmEVkxOfTLnmZFWIH0iZhZT1H2TbOq55xssQGEJHEaIm+PgoUaZbRvQTNTluNOEfb1ZRy6D3BOw=="],
    ["js", `${CDN}leaflet/1.9.4/leaflet.min.js`, "sha512-puJW3E/qXDqYp9IfhAI54BJEaWIfloJ7JWs7OeD5i6ruC9JZL1gERT1wjtwXFlh7CjE7ZJ+/vcRZRkIYIb6p4g=="],
    ["js", `${CDN}leaflet.markercluster/1.5.3/leaflet.markercluster.js`, "sha512-OFs3W4DIZ5ZkrDhBFtsCP6JXtMEDGmhl0QPlmWYBJay40TT1n3gt2Xuw8Pf/iezgW9CdabjkNChRqozl/YADmg=="],
  ];
  const ESRI = "https://server.arcgisonline.com/ArcGIS/rest/services/Canvas/";
  const TILES = `${ESRI}World_Dark_Gray_Base/MapServer/tile/{z}/{y}/{x}`;
  const LABELS = `${ESRI}World_Dark_Gray_Reference/MapServer/tile/{z}/{y}/{x}`;
  const ATTRIBUTION = 'Tiles &copy; Esri &mdash; Esri, HERE, Garmin, &copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors &middot; places: <a href="https://www.geonames.org/">GeoNames</a>';

  let wrap = null;
  let box = null;
  let map = null;
  let layer = null;
  let loading = null;
  let lastPin = null;
  const pins = new Map();

  function asset([kind, url, integrity]) {
    return new Promise((resolve, reject) => {
      const el = document.createElement(kind === "css" ? "link" : "script");
      if (kind === "css") { el.rel = "stylesheet"; el.href = url; } else { el.src = url; el.async = false; }
      if (integrity) { el.integrity = integrity; el.crossOrigin = "anonymous"; }
      el.onload = resolve;
      el.onerror = () => reject(new Error(url));
      document.head.append(el);
    });
  }

  function mount() {
    if (wrap) return;
    wrap = document.createElement("section");
    wrap.className = "atlas";
    wrap.setAttribute("aria-label", "map");
    box = document.createElement("div");
    box.className = "atlas-map";
    box.textContent = "loading map…";
    wrap.append(box);
    list.after(wrap);
  }

  function libraries() {
    if (!loading) {
      const css = script && script.dataset.css;
      loading = Promise.all([...assets.map(asset), css && asset(["css", css])]);
      loading.catch(() => {
        loading = null;
        box.textContent = "the map couldn't load. try again later.";
      });
    }
    return loading;
  }

  function pinFor(el) {
    if (pins.has(el)) return pins.get(el);
    let pin = null;
    const geo = (el.dataset.geo || "").split(",").map(Number);
    if (geo.length === 2 && geo.every(Number.isFinite)) {
      const name = el.dataset.names.split("|")[0];
      const from = el.querySelector(".from");
      const place = from ? from.textContent.trim() : "";
      const status = ["active", "inactive"].includes(el.dataset.status) ? el.dataset.status : "";
      pin = L.marker(geo, {
        icon: L.divIcon({ className: `pin ${status}`, iconSize: [12, 12], html: "" }),
        keyboard: true,
        riseOnHover: true,
      });
      pin.band = el;
      pin.bindTooltip(() => {
        const tip = document.createElement("span");
        tip.append(document.createElement("b"), document.createElement("span"));
        tip.firstChild.textContent = name;
        tip.lastChild.textContent = place;
        return tip;
      }, { direction: "top", offset: [0, -8], className: "pin-tip" });
      pin.on("add", () => pin.getElement().setAttribute("aria-label", place ? `${name}, ${place}` : name));
      pin.on("click", () => {
        lastPin = pin;
        window.catalogue.open(el);
      });
    }
    pins.set(el, pin);
    return pin;
  }

  function clusterIcon(cluster) {
    const n = cluster.getChildCount();
    const size = n < 10 ? 30 : n < 50 ? 36 : n < 200 ? 44 : 52;
    return L.divIcon({ className: "cluster", html: `<span>${n}</span>`, iconSize: [size, size] });
  }

  function build() {
    box.textContent = "";
    map = L.map(box, {
      center: [30, 0],
      zoom: 2,
      minZoom: 2,
      maxZoom: 12,
      worldCopyJump: true,
      zoomControl: true,
      attributionControl: true,
    });
    map.attributionControl.setPrefix(false);
    L.tileLayer(TILES, { maxNativeZoom: 16, attribution: ATTRIBUTION }).addTo(map);
    map.createPane("labels").style.zIndex = 450;
    L.tileLayer(LABELS, { maxNativeZoom: 16, pane: "labels" }).addTo(map);
    layer = L.markerClusterGroup({
      showCoverageOnHover: false,
      spiderfyOnMaxZoom: true,
      maxClusterRadius: 48,
      spiderLegPolylineOptions: { weight: 1, color: "#9a958a", opacity: 0.6 },
      iconCreateFunction: clusterIcon,
      chunkedLoading: true,
    });
    map.addLayer(layer);
  }

  let fitted = null;
  function update() {
    if (!map) return;
    const shown = [...list.querySelectorAll("a.band:not([hidden])")];
    const placed = shown.map(pinFor).filter(Boolean);
    layer.clearLayers();
    layer.addLayers(placed);
    const params = new URLSearchParams(location.search);
    params.delete("sort");
    params.delete("dir");
    const key = params.toString();
    if (key === fitted) return;
    fitted = key;
    if (!placed.length) return;
    const points = placed.map((p) => p.getLatLng());
    const bounds = L.latLngBounds(points);
    map.fitBounds(bounds, { padding: [40, 40], maxZoom: 7, animate: false });
    if (!map.getBounds().contains(bounds)) {
      const lng = points.reduce((sum, p) => sum + p.lng, 0) / points.length;
      map.setView([bounds.getCenter().lat, lng], map.getZoom(), { animate: false });
    }
  }

  function show() {
    mount();
    libraries().then(() => {
      if (!map) build();
      map.invalidateSize();
      update();
    }, () => {});
  }

  list.addEventListener("filtered", () => { if (root.dataset.view === "map") update(); });
  new MutationObserver(() => { if (root.dataset.view === "map") show(); })
    .observe(root, { attributes: true, attributeFilter: ["data-view"] });
  const panel = document.getElementById("panel");
  if (panel) {
    new MutationObserver(() => {
      if (!panel.hidden || root.dataset.view !== "map" || !lastPin) return;
      const el = lastPin.getElement();
      if (el && el.isConnected) el.focus({ preventScroll: true });
    }).observe(panel, { attributes: true, attributeFilter: ["hidden"] });
  }

  if (root.dataset.view === "map") show();
})();
