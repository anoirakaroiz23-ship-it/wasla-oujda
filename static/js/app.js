/* Wasla Oujda — client temps réel (Server-Sent Events) + cartes Leaflet */
(function () {
  const W = (window.WASLA = window.WASLA || {});

  // ------------------------------------------------------------------ utils
  W.levelColor = function (lvl, blocked) {
    if (blocked) return "#9B59B6";
    if (lvl < 1.25) return "#22B36B";
    if (lvl < 1.5) return "#F2C200";
    if (lvl < 1.8) return "#F07F1A";
    return "#E03E3E";
  };
  W.levelText = function (lvl) {
    if (lvl < 1.25) return "Fluide";
    if (lvl < 1.5) return "Chargé";
    if (lvl < 1.8) return "Dense";
    return "Très dense";
  };
  W.esc = (s) => String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

  W.toast = function (title, msg, kind, link) {
    const box = document.getElementById("toasts");
    if (!box) return;
    const t = document.createElement("div");
    t.className = "toast " + (kind || "");
    t.innerHTML = "<b>" + W.esc(title) + "</b>" + W.esc(msg) + (link ? ' <a href="' + link + '">Recalculer →</a>' : "");
    box.appendChild(t);
    setTimeout(() => t.remove(), kind === "alert" ? 15000 : 6000);
  };

  // ------------------------------------------------------------------ cartes
  W.createMap = function (id, opts) {
    opts = opts || {};
    const net = W.NET;
    const map = L.map(id, { zoomControl: true, attributionControl: true }).setView(net.center, opts.zoom || 13);
    const style = opts.dark ? "dark_all" : "light_all";
    L.tileLayer("https://{s}.basemap.cartocdn.com/" + style + "/{z}/{x}/{y}{r}.png", {
      attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> &copy; <a href="https://carto.com/">CARTO</a>',
      subdomains: "abcd", maxZoom: 19,
    }).addTo(map);
    map.attributionControl.setPrefix('<a href="https://leafletjs.com">Leaflet</a>');
    return map;
  };

  W.addStops = function (map, opts) {
    opts = opts || {};
    const layer = L.layerGroup().addTo(map);
    W.NET.places.forEach((p) => {
      const m = L.circleMarker([p.lat, p.lon], { radius: 5, color: opts.dark ? "#0B1D2E" : "#fff", weight: 2, fillColor: opts.dark ? "#DCE6EF" : "#0B1D2E", fillOpacity: 1 });
      m.bindTooltip(p.name, { direction: "top", className: opts.labels ? "stop-lbl" : "", permanent: !!opts.labels, offset: [0, -4] });
      m.addTo(layer);
    });
    return layer;
  };

  W.addLines = function (map, opacity) {
    const layer = L.layerGroup().addTo(map);
    W.NET.lines.forEach((l) => {
      L.polyline(l.coords, { color: l.color, weight: 4, opacity: opacity || 0.35 }).bindTooltip(l.name).addTo(layer);
    });
    return layer;
  };

  // Couche temps réel : trafic par tronçon, bus, incidents
  W.LiveLayer = function (map, opts) {
    opts = opts || {};
    this.map = map;
    this.segs = {};
    this.buses = {};
    this.incs = {};
    this.gSeg = L.layerGroup().addTo(map);
    this.gBus = L.layerGroup().addTo(map);
    this.gInc = L.layerGroup().addTo(map);
    this.showTraffic = opts.traffic !== false;
  };
  W.LiveLayer.prototype.update = function (s) {
    if (this.showTraffic) {
      s.segments.forEach((g) => {
        const c = W.levelColor(g.level, g.blocked);
        let pl = this.segs[g.id];
        const tip = (g.blocked ? "⛔ Fermé" : W.levelText(g.level) + " · ×" + g.level.toFixed(2));
        if (!pl) {
          pl = L.polyline([g.a, g.b], { color: c, weight: 7, opacity: 0.85, lineCap: "round" }).bindTooltip(tip).addTo(this.gSeg);
          this.segs[g.id] = pl;
        } else {
          pl.setStyle({ color: c, dashArray: g.blocked ? "6 8" : null });
          pl.setTooltipContent(tip);
        }
      });
    }
    const seen = {};
    s.buses.forEach((b) => {
      seen[b.bus] = 1;
      let m = this.buses[b.bus];
      const html = '<div class="bus-ic" style="background:' + b.color + '">' + b.line + "</div>";
      const tip = "<b>Bus " + b.bus + " · " + b.line + "</b><br>Prochain arrêt : " + W.esc(b.next_stop) + "<br>Retard estimé : " + b.delay + " min<br>Occupation : " + b.occupancy + " %";
      if (!m) {
        m = L.marker([b.lat, b.lon], { icon: L.divIcon({ html: html, className: "", iconSize: [22, 22], iconAnchor: [11, 11] }), zIndexOffset: 500 }).bindTooltip(tip).addTo(this.gBus);
        this.buses[b.bus] = m;
      } else {
        m.setLatLng([b.lat, b.lon]);
        m.setTooltipContent(tip);
      }
    });
    const iseen = {};
    s.incidents.forEach((i) => {
      iseen[i.id] = 1;
      if (!this.incs[i.id]) {
        this.incs[i.id] = L.marker([i.lat, i.lon], { icon: L.divIcon({ html: '<div class="inc-ic">' + i.icon + "</div>", className: "", iconSize: [26, 26], iconAnchor: [13, 13] }), zIndexOffset: 800 })
          .bindTooltip("<b>" + i.id + " · " + W.esc(i.label) + "</b><br>" + W.esc(i.where) + "<br>Depuis " + i.created)
          .addTo(this.gInc);
      }
    });
    Object.keys(this.incs).forEach((k) => { if (!iseen[k]) { this.gInc.removeLayer(this.incs[k]); delete this.incs[k]; } });
  };

  // ------------------------------------------------------------------ flux SSE
  W.on = function (kind, fn) { document.addEventListener("wasla:" + kind, (e) => fn(e.detail)); };

  function rainLabel(r) { return r <= 0.05 ? "Temps sec" : r < 0.4 ? "Pluie légère" : r < 0.75 ? "Pluie modérée" : "Forte pluie"; }

  function connect() {
    const live = document.getElementById("live-ind");
    const es = new EventSource("/stream");
    es.onopen = () => live && live.classList.remove("off");
    es.onerror = () => live && live.classList.add("off");
    es.onmessage = (m) => {
      let msg;
      try { msg = JSON.parse(m.data); } catch (e) { return; }
      if (msg.kind === "snapshot") {
        W.last = msg.data;
        const s = msg.data;
        const set = (id, v) => { const el = document.getElementById(id); if (el) el.textContent = v; };
        set("live-time", s.time);
        set("live-rain", rainLabel(s.rain));
        set("live-traffic", W.levelText(s.avg_level) + " (×" + s.avg_level.toFixed(2) + ")");
        set("live-inc", s.incidents.length);
      }
      if (msg.kind === "event" && msg.data.topic === "route.alert") {
        const a = msg.data.payload;
        W.toast("⚠️ Votre trajet " + a.origin.split(" (")[0] + " → " + a.dest.split(" (")[0], a.message + ". Un nouvel itinéraire est disponible.", "alert", W.lastTripUrl || "/trajet");
      }
      document.dispatchEvent(new CustomEvent("wasla:" + msg.kind, { detail: msg.data }));
    };
  }
  document.addEventListener("DOMContentLoaded", () => { if (document.getElementById("live-ind")) connect(); });

  // ------------------------------------------------------------------ fil d'événements
  W.renderEvent = function (ev) {
    const fam = ev.topic.split(".")[0];
    const p = ev.payload || {};
    let txt = "";
    if (ev.topic === "incident.reported") txt = p.icon + " " + p.label + " · " + p.where;
    else if (ev.topic === "incident.cleared") txt = "✅ Fin : " + p.label + " · " + p.where;
    else if (ev.topic === "traffic.sensor.speed") txt = p.where + " · " + p.speed_kmh + " km/h (×" + p.observed_vs_predicted + " vs prévu)";
    else if (ev.topic === "weather.update") txt = "🌧️ " + p.label;
    else if (ev.topic === "trip.requested") txt = p.from + " → " + p.to + " · départ " + p.depart;
    else if (ev.topic === "route.computed") txt = p.from + " → " + p.to + " · " + p.duration + " min · " + (p.modes || []).join(" + ");
    else if (ev.topic === "route.alert") txt = "Alerte envoyée à " + p.user + " : " + p.message;
    else if (ev.topic === "prediction.updated") txt = "Prévisions v" + p.version + " (cause : " + p.cause + ")";
    else if (ev.topic === "gps.bus.position") txt = "Bus " + p.bus + " · " + p.line;
    else txt = JSON.stringify(p);
    const d = document.createElement("div");
    d.className = "ev";
    d.innerHTML = '<div class="tm">' + ev.time + '</div><div><div class="tp ' + fam + '">' + ev.topic + '</div><div class="pl">' + W.esc(txt) + "</div></div>";
    return d;
  };
})();
