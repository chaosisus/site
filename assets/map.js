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
  const WEB_ZOOM = 11;
  const NAME_ZOOM = 8;
  const WEB_MAX = 150;
  const THUMB = 48;
  const LABEL_W = 104;
  const LABEL_H = 30;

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
      pin = L.marker(geo, {
        icon: pinIcon(el, map ? map.getZoom() >= NAME_ZOOM : false),
        keyboard: true,
        riseOnHover: true,
      });
      pin.band = el;
      pin.rank = pins.size;
      pin.bindTooltip(() => {
        const tip = document.createElement("span");
        tip.append(document.createElement("b"), document.createElement("span"));
        tip.firstChild.textContent = name;
        tip.lastChild.textContent = place;
        return tip;
      }, { direction: "top", offset: [0, -26], className: "pin-tip" });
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
    box.addEventListener("error", (e) => {
      const pic = e.target;
      if (!(pic instanceof HTMLImageElement) || !pic.closest(".tag-photo")) return;
      pic.closest(".tag").classList.add("bare");
      pic.closest(".tag-photo").remove();
    }, true);
    map = L.map(box, {
      center: [30, 0],
      zoom: 2,
      minZoom: 2,
      maxZoom: 16,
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
      spiderfyOnMaxZoom: false,
      zoomToBoundsOnClick: false,
      maxClusterRadius: 60,
      spiderLegPolylineOptions: { weight: 1, color: "#9a958a", opacity: 0.6 },
      iconCreateFunction: clusterIcon,
      chunkedLoading: true,
    });
    layer.on("clusterclick", (e) => {
      const zoom = map.getZoom();
      const fit = map.getBoundsZoom(e.layer.getBounds());
      const to = fit >= WEB_ZOOM ? Math.max(WEB_ZOOM, zoom + 1) : Math.min(zoom + 2, fit);
      map.setView(e.layer.getLatLng(), Math.max(to, zoom + 1));
    });
    map.addLayer(layer);
    map.on("zoomend moveend", spread);
  }

  let cards = null;
  let named = null;
  let placed = [];

  function photoOf(el) {
    const img = el.querySelector("img");
    return (img && img.getAttribute("src")) || "";
  }

  function pinIcon(el, withName) {
    if (!withName) return L.divIcon({ className: "cluster", html: "<span>1</span>", iconSize: [30, 30] });
    const src = photoOf(el);
    const name = document.createElement("span");
    name.className = "tag-name";
    name.textContent = el.dataset.names.split("|")[0];
    let photo = "";
    if (src) {
      const pic = document.createElement("img");
      pic.src = src;
      pic.alt = "";
      photo = `<span class="tag-photo">${pic.outerHTML}</span>`;
    }
    return L.divIcon({
      className: src ? "tag" : "tag bare",
      html: photo + name.outerHTML,
      iconSize: [LABEL_W, src ? THUMB + LABEL_H : 24],
      iconAnchor: [LABEL_W / 2, src ? THUMB / 2 : 12],
    });
  }

  function tagFor(pin) {
    const el = pin.band;
    const tag = L.marker(pin.getLatLng(), { icon: pinIcon(el, true), keyboard: true });
    tag.on("add", () => tag.getElement().setAttribute("aria-label", el.dataset.names.split("|")[0]));
    tag.on("click", () => {
      lastPin = pin;
      window.catalogue.open(el);
    });
    return tag;
  }

  function web(n) {
    if (n === 1) return [L.point(0, 0)];
    const spots = [];
    for (let ring = 1; spots.length < n; ring++) {
      const ry = 64 + ring * 88;
      const rx = ry * 2.1;
      const circ = Math.PI * (3 * (rx + ry) - Math.sqrt((3 * rx + ry) * (rx + 3 * ry)));
      const count = Math.min(Math.max(5, Math.floor(circ / (LABEL_W + 18))), n - spots.length);
      for (let i = 0; i < count; i++) {
        const angle = (2 * Math.PI * i) / count + ring * 0.45 - Math.PI / 2;
        spots.push(L.point(Math.cos(angle) * rx, Math.sin(angle) * ry));
      }
    }
    return spots;
  }

  function spread() {
    if (!map) return;
    const zoom = map.getZoom();
    const labels = zoom >= NAME_ZOOM;
    if (labels !== named) {
      named = labels;
      placed.forEach((p) => p.setIcon(pinIcon(p.band, labels)));
    }
    const view = map.getBounds().pad(0.8);
    const near = zoom >= WEB_ZOOM ? placed.filter((p) => view.contains(p.getLatLng())) : [];
    if (cards) { map.removeLayer(cards); cards = null; }
    if (!near.length || near.length > WEB_MAX) {
      if (!map.hasLayer(layer)) map.addLayer(layer);
      return;
    }
    if (map.hasLayer(layer)) map.removeLayer(layer);
    cards = L.layerGroup();
    const groups = new Map();
    near.forEach((p) => {
      const ll = p.getLatLng();
      const key = `${ll.lat.toFixed(1)},${ll.lng.toFixed(1)}`;
      if (!groups.has(key)) groups.set(key, []);
      groups.get(key).push(p);
    });
    groups.forEach((members) => {
      const origin = map.latLngToLayerPoint(members[0].getLatLng());
      const spots = web(members.length);
      members.forEach((pin, i) => {
        const at = map.layerPointToLatLng(origin.add(spots[i]));
        const tag = tagFor(pin);
        tag.setLatLng(at);
        if (members.length > 1) {
          cards.addLayer(L.polyline([members[0].getLatLng(), at], { weight: 1, color: "#9a958a", opacity: 0.5, interactive: false }));
        }
        cards.addLayer(tag);
      });
    });
    cards.addTo(map);
  }

  let fitted = null;
  function update() {
    if (!map) return;
    const shown = [...list.querySelectorAll("a.band:not([hidden])")];
    placed = shown.map(pinFor).filter(Boolean);
    layer.clearLayers();
    layer.addLayers(placed);
    spread();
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
