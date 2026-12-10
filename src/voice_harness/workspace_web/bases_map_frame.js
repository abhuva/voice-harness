(() => {
  "use strict";
  const surface = document.getElementById("map");
  const feedback = document.getElementById("status");
  const list = document.getElementById("locations");
  const svg = "http://www.w3.org/2000/svg";
  const shapeTags = new Set(["path", "line", "circle", "rect", "polyline", "polygon", "ellipse"]);
  const shapeAttributes = new Set(["d", "x", "y", "x1", "x2", "y1", "y2", "cx", "cy", "rx", "ry", "r", "width", "height", "points"]);

  function https(value) {
    try {
      const url = new URL(value);
      if (url.protocol === "https:" && !url.username && !url.password) return value;
    } catch { /* Invalid tile address. */ }
    return null;
  }

  async function mapStyle(layout) {
    const dark = matchMedia("(prefers-color-scheme: dark)").matches;
    const configured = (dark ? layout.mapTilesDark : null) || layout.mapTiles;
    const urls = (Array.isArray(configured) ? configured : [configured]).filter(https);
    if (Array.isArray(configured) && !configured.length) return { version: 8, sources: {}, layers: [] };
    if (!urls.length) return "https://tiles.openfreemap.org/styles/" + (dark ? "dark" : "liberty");
    const style = { version: 8, sources: {}, layers: [] };
    for (const [index, url] of urls.entries()) {
      const key = "tiles-" + index;
      if (!url.includes("{z}")) {
        const response = await fetch(url, { credentials: "omit", signal: AbortSignal.timeout(6000) });
        if (!response.ok) throw new Error("Tile configuration is unavailable.");
        const description = await response.json();
        if (description.version === 8 && description.sources && Array.isArray(description.layers)) return description;
        if (!Array.isArray(description.tiles)) throw new Error("Unsupported tile configuration.");
        if (Array.isArray(description.vector_layers) && description.vector_layers.length) {
          style.sources[key] = { type: "vector", url };
          for (const [layerIndex, layer] of description.vector_layers.entries()) {
            for (const [geometry, type, paint] of [
              ["Polygon", "fill", { "fill-color": "#9cc6aa", "fill-opacity": .6 }],
              ["LineString", "line", { "line-color": "#617683", "line-width": 1 }],
              ["Point", "circle", { "circle-color": "#617683", "circle-radius": 2 }],
            ]) style.layers.push({ id: `${key}-${layerIndex}-${type}`, type, source: key, "source-layer": layer.id,
              filter: ["==", ["geometry-type"], geometry], paint });
          }
          continue;
        }
      }
      style.sources[key] = { type: "raster", tileSize: 256, ...(url.includes("{z}") ? { tiles: [url] } : { url }) };
      style.layers.push({ id: key, type: "raster", source: key });
    }
    return style;
  }

  function child(parent, tag, text) {
    const node = document.createElement(tag);
    node.textContent = text;
    parent.append(node);
    return node;
  }

  function openButton(parent, marker, origin) {
    if (!marker.open) return;
    const button = child(parent, "button", "Open note");
    button.addEventListener("click", () => window.parent.postMessage({ type: "bases-map-open", id: marker.id }, origin));
  }

  function pin(marker, symbols) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "map-pin";
    button.title = marker.title;
    button.setAttribute("aria-label", marker.title);
    button.dataset.coordinates = marker.coordinates.join(", ");
    if (typeof marker.color === "string" && CSS.supports("color", marker.color)) button.style.backgroundColor = marker.color;
    const shapes = Object.hasOwn(symbols, marker.icon) && symbols[marker.icon];
    if (!shapes) { button.textContent = "•"; return button; }
    const icon = document.createElementNS(svg, "svg");
    for (const [name, value] of Object.entries({ viewBox: "0 0 24 24", fill: "none", stroke: "currentColor",
      "stroke-width": "2", "stroke-linecap": "round", "stroke-linejoin": "round", "aria-hidden": "true" }))
      icon.setAttribute(name, value);
    for (const [tag, attrs] of shapes) {
      if (!shapeTags.has(tag)) continue;
      const shape = document.createElementNS(svg, tag);
      for (const [key, value] of Object.entries(attrs)) if (shapeAttributes.has(key)) shape.setAttribute(key, value);
      icon.append(shape);
    }
    button.append(icon);
    return button;
  }

  async function show(data, origin) {
    const { layout, markers, icons } = data;
    const positions = markers.map(marker => [...marker.coordinates].reverse());
    const center = layout.center ? [...layout.center].reverse() : positions[0] ?? [0, 0];
    const empty = { version: 8, sources: {}, layers: [] };
    const map = new maplibregl.Map({ container: surface, style: empty, center, zoom: layout.defaultZoom ?? 3,
      minZoom: layout.minZoom, maxZoom: layout.maxZoom, cooperativeGestures: true,
      transformRequest: url => ({ url: https(url) ?? "https://invalid.invalid/", credentials: "omit" }) });
    map.addControl(new maplibregl.NavigationControl());
    map.on("error", () => { feedback.textContent = "Some map tiles are unavailable."; });
    if (positions.length > 1 && !layout.center && layout.defaultZoom === null) {
      const bounds = new maplibregl.LngLatBounds(positions[0], positions[0]);
      positions.slice(1).forEach(position => bounds.extend(position));
      map.fitBounds(bounds, { padding: 45, duration: 0, maxZoom: 14 });
    }
    markers.forEach((marker, index) => {
      const button = pin(marker, icons);
      const details = document.createElement("div");
      details.className = "map-details";
      child(details, "strong", marker.title);
      for (const [label, value] of marker.properties) if (value) child(details, "p", `${label}: ${value}`);
      openButton(details, marker, origin);
      new maplibregl.Marker({ element: button }).setLngLat(positions[index])
        .setPopup(new maplibregl.Popup({ offset: 19 }).setDOMContent(details)).addTo(map);
    });
    feedback.textContent = markers.length ? "" : "No results with coordinates.";
    window.parent.postMessage({ type: "bases-map-ready", rendered: true }, origin);
    try { map.setStyle(await mapStyle(layout)); }
    catch { feedback.textContent = "Map background unavailable."; }
  }

  const receive = event => {
    if (event.source !== window.parent || !/^http:\/\/127\.0\.0\.1:\d+$/.test(event.origin)
        || event.data?.type !== "bases-map") return;
    window.removeEventListener("message", receive);
    void show(event.data, event.origin).catch(() => {
      feedback.textContent = "The map renderer is unavailable. Locations are listed below.";
      surface.hidden = true;
      list.hidden = false;
      for (const marker of event.data.markers) {
        const item = child(list, "li", `${marker.title} (${marker.coordinates.join(", ")}) `);
        openButton(item, marker, event.origin);
      }
      window.parent.postMessage({ type: "bases-map-ready", rendered: false }, event.origin);
    });
  };
  window.addEventListener("message", receive);
})();
