"use strict";

const DEFAULT_REFRESH_MS = 60000;
const DEFAULT_STALE_MS = 15 * 60 * 1000;
const SVG_NS = "http://www.w3.org/2000/svg";
const HEX_COLOR_RE = /^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$/;
const THEME_COLOR_KEYS = ["good", "warn", "bad", "bg", "panel", "tile", "border", "text", "muted"];

const DEMO_PARAM = (new URLSearchParams(window.location.search).get("demo") || "").toLowerCase();
const IS_DEMO = DEMO_PARAM === "1" || DEMO_PARAM === "true";
const TAURI = window.__TAURI__;
const IS_DESKTOP = Boolean(TAURI && TAURI.core && typeof TAURI.core.invoke === "function");

const PAGE_DEFS = {
  overview: { target: "sec-overview", label: "Overview" },
  services: { target: "sec-services", label: "Services" },
  storage: { target: "sec-storage", label: "Storage" },
  backups: { target: "sec-backups", label: "Backups" },
  skills: { target: "sec-skills", label: "Skills" },
  jobs: { target: "sec-jobs", label: "Jobs" },
  ci: { target: "sec-ci", label: "CI" },
  log: { target: "sec-log", label: "Log" },
};
const DEFAULT_PAGES = Object.keys(PAGE_DEFS);

const ICON_PATHS = {
  host: ["M4 5h16v6H4z", "M4 13h16v6H4z", "M8 8h.01", "M8 16h.01"],
  pulse: ["M3 12h4l3-7 4 14 3-7h4"],
  sparkle: ["M12 3l2.2 4.8L19 10l-4.8 2.2L12 17l-2.2-4.8L5 10l4.8-2.2z"],
  link: ["M10 13a5 5 0 0 0 7.07 0l2.83-2.83a5 5 0 0 0-7.07-7.07L11 4.93", "M14 11a5 5 0 0 0-7.07 0L4.1 13.83a5 5 0 0 0 7.07 7.07L13 19.07"],
  services: ["M3 4h18v6H3z", "M3 14h18v6H3z", "M7 7h.01", "M7 17h.01"],
  storage: ["M4 6a8 3 0 1 0 16 0a8 3 0 1 0 -16 0", "M4 6v6c0 1.66 3.58 3 8 3s8-1.34 8-3V6", "M4 12v6c0 1.66 3.58 3 8 3s8-1.34 8-3v-6"],
  jobs: ["M12 3a9 9 0 1 0 0 18a9 9 0 1 0 0 -18", "M12 7v5l3 2"],
  ci: ["M6 6a2.5 2.5 0 1 0 0 .01", "M18 18a2.5 2.5 0 1 0 0 .01", "M6 18a2.5 2.5 0 1 0 0 .01", "M6 8.5v7", "M8.5 18h7"],
  backups: ["M12 3l7 3v6c0 4.5-3 7.8-7 9-4-1.2-7-4.5-7-9V6z", "M9.5 12.2l1.8 1.8 3.5-3.8"],
  heart: ["M12 20s-7-4.4-9-8.5C1.5 8.5 3.6 5 7 5c2 0 3.5 1 5 2.8C13.5 6 15 5 17 5c3.4 0 5.5 3.5 4 6.5C19 15.6 12 20 12 20z"],
  alert: ["M12 3L2 20h20z", "M12 9v5", "M12 17h.01"],
};

let lastData = null;
let skillQuery = "";
let appTitle = "Homelab Hub";
let refreshMs = DEFAULT_REFRESH_MS;
let staleMs = DEFAULT_STALE_MS;
let refreshTimer = null;
let currentRoute = "overview";
let enabledRoutes = new Map(Object.entries(PAGE_DEFS));
const detailsState = new Map();

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = String(text);
  return node;
}

function clear(node) {
  while (node.firstChild) node.removeChild(node.firstChild);
}

function setVisible(node, show) {
  if (!node) return;
  node.classList.toggle("hidden", !show);
  node.hidden = !show;
}

function svgIcon(name, className, size = 15) {
  const svg = document.createElementNS(SVG_NS, "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("width", String(size));
  svg.setAttribute("height", String(size));
  svg.setAttribute("fill", "none");
  svg.setAttribute("stroke", "currentColor");
  svg.setAttribute("stroke-width", "1.9");
  svg.setAttribute("stroke-linecap", "round");
  svg.setAttribute("stroke-linejoin", "round");
  svg.setAttribute("aria-hidden", "true");
  if (className) svg.setAttribute("class", className);
  for (const d of ICON_PATHS[name] || []) {
    const p = document.createElementNS(SVG_NS, "path");
    p.setAttribute("d", d);
    svg.appendChild(p);
  }
  return svg;
}

function makePanelHead(iconName, title, rightNode) {
  const head = el("div", "panel-head");
  const left = el("div", "panel-title-wrap");
  left.appendChild(svgIcon(iconName, "title-icon", 15));
  left.appendChild(el("h2", "panel-title", title));
  head.appendChild(left);
  if (rightNode) head.appendChild(rightNode);
  return head;
}

function makeDot(tone) {
  return el("span", `dot ${tone || ""}`.trim());
}

function makeBar(pct, tone) {
  const p = el("progress", `bar ${tone || ""}`.trim());
  p.max = 100;
  p.value = Math.max(0, Math.min(100, Number(pct) || 0));
  return p;
}

function fmtGiB(bytes) {
  if (bytes === null || bytes === undefined || Number.isNaN(Number(bytes))) return "--";
  const b = Number(bytes);
  if (b >= 1024 ** 3) return `${(b / 1024 ** 3).toFixed(1)} GiB`;
  if (b >= 1024 ** 2) return `${(b / 1024 ** 2).toFixed(1)} MiB`;
  return `${(b / 1024).toFixed(0)} KiB`;
}

function fmtUptime(sec) {
  if (!sec && sec !== 0) return "--";
  const d = Math.floor(sec / 86400);
  const h = Math.floor((sec % 86400) / 3600);
  const m = Math.floor((sec % 3600) / 60);
  if (d > 0) return `${d}d ${h}h`;
  if (h > 0) return `${h}h ${m}m`;
  return `${m}m`;
}

function relTime(iso) {
  if (!iso) return "--";
  const t = Date.parse(iso);
  if (Number.isNaN(t)) return iso;
  const diffS = Math.round((Date.now() - t) / 1000);
  const absS = Math.abs(diffS);
  let label;
  if (absS < 60) label = `${absS}s`;
  else if (absS < 3600) label = `${Math.round(absS / 60)} min`;
  else if (absS < 86400) label = `${(absS / 3600).toFixed(1)} h`;
  else label = `${Math.round(absS / 86400)} d`;
  return diffS >= 0 ? `${label} ago` : `in ${label}`;
}

function timeSpan(iso, fallback = "--") {
  const span = el("span", null, iso ? relTime(iso) : fallback);
  if (iso) span.title = iso;
  return span;
}

function shortTime(iso) {
  if (!iso) return "--:--:--";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "--:--:--";
  return d.toTimeString().slice(0, 8);
}

function pctTone(pct, warnAt = 75, badAt = 90) {
  if (pct >= badAt) return "bad";
  if (pct >= warnAt) return "warn";
  return "good";
}

function isContainerUp(c) {
  return c.state === "running" && c.health !== "unhealthy";
}

function parseSafeHttpUrl(url) {
  if (typeof url !== "string") return null;
  const trimmed = url.trim();
  if (!trimmed) return null;
  try {
    const parsed = new URL(trimmed);
    if (parsed.protocol !== "http:" && parsed.protocol !== "https:") return null;
    if (parsed.username || parsed.password) return null;
    return parsed;
  } catch (_err) {
    return null;
  }
}

function isHttpUrl(url) {
  return parseSafeHttpUrl(url) !== null;
}

function makeExtLink(className, text, url) {
  const parsed = parseSafeHttpUrl(url);
  if (!parsed) return el("span", className, text);
  const a = el("a", className, text);
  a.href = parsed.href;
  if (IS_DESKTOP) {
    a.addEventListener("click", (ev) => {
      ev.preventDefault();
      TAURI.core.invoke("open_external_url", { url: parsed.href }).catch(() => {});
    });
  } else {
    a.target = "_blank";
    a.rel = "noopener noreferrer";
  }
  return a;
}

function containerTone(c) {
  if (c.state !== "running") return "bad";
  if (c.health === "unhealthy") return "bad";
  if (c.health === "starting") return "warn";
  return "good";
}

function backupTone(ageH) {
  if (ageH === null || ageH === undefined) return "bad";
  if (ageH < 30) return "good";
  if (ageH < 50) return "warn";
  return "bad";
}

function findExtra(data, keys) {
  if (!data) return null;
  for (const k of keys) {
    if (data[k] !== undefined && data[k] !== null) return data[k];
  }
  const extras = data.extras;
  if (extras && typeof extras === "object") {
    for (const k of keys) {
      if (extras[k] !== undefined && extras[k] !== null) return extras[k];
    }
    for (const val of Object.values(extras)) {
      if (val && typeof val === "object") {
        for (const k of keys) {
          if (val[k] !== undefined && val[k] !== null) return val[k];
        }
      }
    }
  }
  return null;
}

function getSkills(data) {
  const raw = findExtra(data, ["skills"]);
  if (Array.isArray(raw)) return raw;
  if (raw && Array.isArray(raw.items)) return raw.items;
  return [];
}

function getJobs(data) {
  const raw = findExtra(data, ["cron", "jobs"]);
  if (Array.isArray(raw)) return raw;
  if (raw && Array.isArray(raw.items)) return raw.items;
  return [];
}

function getCI(data) {
  const raw = findExtra(data, ["github", "ci"]);
  if (raw && Array.isArray(raw.repos)) return raw;
  if (Array.isArray(raw)) return { fetched_at: null, repos: raw };
  return { fetched_at: null, repos: [] };
}

function getQuota(data) {
  const raw = findExtra(data, ["quota"]);
  if (raw && Array.isArray(raw.rows)) return raw;
  return null;
}

function hexToRgb(hex) {
  if (!HEX_COLOR_RE.test(hex)) return null;
  const raw = hex.slice(1);
  const full = raw.length === 3 ? raw.split("").map((c) => c + c).join("") : raw;
  const n = parseInt(full, 16);
  return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
}

function applyThemeColors(ui) {
  const colors = { ...(ui?.theme || {}), ...(ui?.colors || {}) };
  if (typeof ui?.accent === "string") colors.accent = ui.accent;

  const rootStyle = document.documentElement.style;
  const accent = typeof colors.accent === "string" ? colors.accent.trim() : "";
  const rgb = hexToRgb(accent);
  if (rgb) {
    rootStyle.setProperty("--accent", accent);
    rootStyle.setProperty("--accent-soft", `rgba(${rgb[0]}, ${rgb[1]}, ${rgb[2]}, 0.14)`);
    rootStyle.setProperty("--accent-border", `rgba(${rgb[0]}, ${rgb[1]}, ${rgb[2]}, 0.72)`);
  }
  for (const key of THEME_COLOR_KEYS) {
    const val = typeof colors[key] === "string" ? colors[key].trim() : "";
    if (HEX_COLOR_RE.test(val)) {
      rootStyle.setProperty(`--${key}`, val);
    }
  }
}

function isPageEnabled(id, data) {
  const src = data?.ui?.sources;
  if (id === "overview" || id === "log") return true;
  if (id === "services") {
    if (src && (typeof src.services === "boolean" || typeof src.docker === "boolean")) {
      return Boolean(src.services || src.docker);
    }
    return Boolean(data?.services);
  }
  if (id === "storage") {
    if (src && typeof src.storage === "boolean") return src.storage;
    const st = data?.storage;
    return Boolean((st?.disks?.length) || (st?.pvesm?.length) || (st?.lvs?.length));
  }
  if (id === "backups") {
    if (src && typeof src.backups === "boolean") return src.backups;
    return Boolean(data?.backups && ((data.backups.items?.length) || data.backups.restic?.configured));
  }
  if (id === "skills") {
    if (src && typeof src.skills === "boolean") return src.skills;
    return getSkills(data).length > 0;
  }
  if (id === "jobs") {
    if (src && typeof src.jobs === "boolean") return src.jobs;
    return getJobs(data).length > 0;
  }
  if (id === "ci") {
    if (src && typeof src.ci === "boolean") return src.ci;
    return getCI(data).repos.length > 0;
  }
  return false;
}

function applyUiConfig(data) {
  const ui = data?.ui || {};
  appTitle = String(ui.title || "Homelab Hub").trim() || "Homelab Hub";
  const titleEl = document.getElementById("app-title");
  if (titleEl) titleEl.textContent = appTitle;

  const rSec = Number(ui.refresh_s);
  if (Number.isFinite(rSec) && rSec > 0) {
    refreshMs = Math.max(5, Math.min(3600, rSec)) * 1000;
  } else {
    refreshMs = DEFAULT_REFRESH_MS;
  }

  const sSec = Number(ui.stale_after_s);
  if (Number.isFinite(sSec) && sSec > 0) {
    staleMs = Math.max(30, sSec) * 1000;
  } else {
    staleMs = DEFAULT_STALE_MS;
  }

  applyThemeColors(ui);

  const hiddenSet = new Set(
    (Array.isArray(ui.hidden_pages) ? ui.hidden_pages : [])
      .map((p) => String(p).trim().toLowerCase())
      .filter(Boolean)
  );
  const rawList = Array.isArray(ui.pages) && ui.pages.length ? ui.pages : DEFAULT_PAGES;
  const ordered = [];
  const seen = new Set();

  for (const item of rawList) {
    const id = String(typeof item === "object" && item ? (item.id || item.route || "") : item)
      .trim()
      .toLowerCase();
    if (!id || seen.has(id) || !Object.prototype.hasOwnProperty.call(PAGE_DEFS, id)) continue;
    if (hiddenSet.has(id) || !isPageEnabled(id, data)) continue;
    const customLabel = typeof item === "object" && item && item.label ? String(item.label).trim() : "";
    seen.add(id);
    ordered.push({
      id,
      target: PAGE_DEFS[id].target,
      label: customLabel || PAGE_DEFS[id].label,
    });
  }

  if (!ordered.length) {
    ordered.push({ id: "overview", ...PAGE_DEFS.overview });
  }

  enabledRoutes = new Map(ordered.map((p) => [p.id, { target: p.target, label: p.label }]));

  const nav = document.getElementById("sidebar-nav");
  if (nav) {
    const btnByRoute = new Map();
    for (const btn of nav.querySelectorAll(".nav-btn")) {
      btnByRoute.set(btn.dataset.route, btn);
    }
    for (const p of ordered) {
      const btn = btnByRoute.get(p.id);
      if (!btn) continue;
      const lbl = btn.querySelector(".nav-label");
      if (lbl) lbl.textContent = p.label;
      setVisible(btn, true);
      nav.appendChild(btn);
    }
    for (const [id, btn] of btnByRoute) {
      if (!enabledRoutes.has(id)) {
        setVisible(btn, false);
        nav.appendChild(btn);
      }
    }
  }

  const filterSelect = document.getElementById("log-filter");
  if (filterSelect) {
    const jobOpt = filterSelect.querySelector('option[value="job"]');
    const ciOpt = filterSelect.querySelector('option[value="ci"]');
    if (jobOpt) jobOpt.hidden = !enabledRoutes.has("jobs");
    if (ciOpt) ciOpt.hidden = !enabledRoutes.has("ci");
    if ((filterSelect.value === "job" && !enabledRoutes.has("jobs")) || (filterSelect.value === "ci" && !enabledRoutes.has("ci"))) {
      filterSelect.value = "all";
    }
  }

  if (!enabledRoutes.has(currentRoute)) {
    applyRoute(parseRoute(window.location.hash));
  } else {
    const meta = enabledRoutes.get(currentRoute) || PAGE_DEFS.overview;
    document.title = `${appTitle} · ${meta.label}`;
  }
}

function renderTitleBar(data, isStale) {
  const hostEl = document.getElementById("title-host");
  const demoEl = document.getElementById("demo-chip");
  const staleEl = document.getElementById("stale-chip");
  const peerEl = document.getElementById("peer-chip");
  const updEl = document.getElementById("updated-at");

  setVisible(demoEl, IS_DEMO);
  setVisible(staleEl, isStale && !IS_DEMO);

  if (!data) {
    hostEl.textContent = "";
    setVisible(peerEl, false);
    updEl.textContent = "No data";
    return;
  }

  hostEl.textContent = data.host?.hostname || "";

  const peer = data.peer;
  if (peer && typeof peer === "object" && peer.online !== undefined) {
    const online = Boolean(peer.online);
    const label = String(peer.label || "Peer");
    peerEl.textContent = `${label} ${online ? "online" : "offline"}`;
    peerEl.className = `chip ${online ? "chip-good" : "chip-muted"}`;
    if (peer.checked_at) peerEl.title = peer.checked_at;
    setVisible(peerEl, true);
  } else {
    setVisible(peerEl, false);
  }

  updEl.textContent = `Updated ${relTime(data.generated_at)}`;
  updEl.title = data.generated_at || "";
}

function renderOverview(data) {
  const hostPanel = document.getElementById("ov-host");
  const sumPanel = document.getElementById("ov-summary");
  const quotaPanel = document.getElementById("ov-quota");
  const linksPanel = document.getElementById("ov-links");

  clear(hostPanel);
  const h = data.host || {};
  const mem = h.mem || {};
  const memPct = mem.total ? Math.round((mem.used / mem.total) * 100) : 0;
  hostPanel.appendChild(makePanelHead("host", "Host", el("span", "panel-meta", h.hostname || "")));

  const kv = el("div", "kv-list");
  const rows = [
    ["CPU", `${h.cpu_pct ?? "--"}% (${h.cpu_count ?? "?"}c)`],
    ["Temp", h.temp_c !== null && h.temp_c !== undefined ? `${h.temp_c} °C` : "--"],
    ["Load", Array.isArray(h.load) ? h.load.map((n) => Number(n).toFixed(2)).join(" / ") : "--"],
    ["Uptime", fmtUptime(h.uptime_s)],
  ];
  for (const [k, v] of rows) {
    const r = el("div", "kv-row");
    r.appendChild(el("span", "kv-k", k));
    r.appendChild(el("span", "kv-v", v));
    kv.appendChild(r);
  }
  const memBlock = el("div", "bar-block");
  const memHead = el("div", "bar-head");
  memHead.appendChild(el("span", "kv-k", "Memory"));
  memHead.appendChild(el("span", "kv-v", `${fmtGiB(mem.used)} / ${fmtGiB(mem.total)} (${memPct}%)`));
  memBlock.appendChild(memHead);
  memBlock.appendChild(makeBar(memPct, pctTone(memPct, 80, 92)));
  kv.appendChild(memBlock);
  hostPanel.appendChild(kv);

  const guests = el("div", "guests-wrap");
  for (const g of h.guests || []) {
    const chip = el("span", "chip");
    chip.appendChild(makeDot(g.status === "running" ? "good" : "muted"));
    chip.appendChild(el("span", null, `${g.name} (${g.vmid})`));
    guests.appendChild(chip);
  }
  if ((h.guests || []).length) hostPanel.appendChild(guests);

  clear(sumPanel);
  const ctrs = data.services?.containers || [];
  const upCount = ctrs.filter(isContainerUp).length;
  const downCount = ctrs.length - upCount;
  const urls = data.services?.urls || [];
  const urlsOk = urls.filter((u) => u.ok).length;
  const urlsDown = urls.length - urlsOk;
  const bks = data.backups?.items || [];
  const bksOk = bks.filter((b) => b.ok).length;
  const bksBad = bks.length - bksOk;
  const jobs = getJobs(data);
  const activeJobs = jobs.filter((j) => j.enabled && j.state !== "paused");
  const jobsOk = activeJobs.filter((j) => j.last_status === "ok" && !j.failure_streak).length;
  const nodes = data.proxmox?.nodes || [];
  const nodesOnline = nodes.filter((n) => n.status === "online").length;

  sumPanel.appendChild(makePanelHead("pulse", "Summary"));
  const grid = el("div", "tile-grid-2");

  const useContainers = Boolean(data.ui?.sources?.docker) || ctrs.length > 0;
  const useServices = !useContainers && (Boolean(data.ui?.sources?.services) || urls.length > 0);
  const stat1 = useContainers
    ? [upCount, "Containers Up", downCount, "Containers Down"]
    : useServices
      ? [urlsOk, "Endpoints Up", urlsDown, "Endpoints Down"]
      : [bksOk, "Backups Healthy", bksBad, "Backups Attention"];

  const upTile = el("div", "tile stat-tile");
  const upLeft = el("div");
  upLeft.appendChild(el("div", "stat-num good", stat1[0]));
  upLeft.appendChild(el("div", "stat-label", stat1[1]));
  upTile.appendChild(upLeft);
  upTile.appendChild(svgIcon("heart", "stat-icon good", 16));
  grid.appendChild(upTile);

  const downTile = el("div", "tile stat-tile");
  const downLeft = el("div");
  downLeft.appendChild(el("div", `stat-num ${stat1[2] ? "bad" : "muted"}`, stat1[2]));
  downLeft.appendChild(el("div", "stat-label", stat1[3]));
  downTile.appendChild(downLeft);
  downTile.appendChild(svgIcon("alert", `stat-icon ${stat1[2] ? "bad" : "muted"}`, 16));
  grid.appendChild(downTile);

  sumPanel.appendChild(grid);
  const sumRows = [];
  if (enabledRoutes.has("services") || urls.length) {
    sumRows.push(["URLs passing", `${urlsOk} / ${urls.length}`]);
  }
  if (enabledRoutes.has("backups") || bks.length) {
    sumRows.push(["Backups healthy", `${bksOk} / ${bks.length}`]);
  }
  if (enabledRoutes.has("jobs") || jobs.length) {
    sumRows.push(["Jobs ok", `${jobsOk} / ${activeJobs.length}`]);
  }
  if (nodes.length) {
    sumRows.push(["Proxmox nodes", `${nodesOnline} / ${nodes.length}`]);
  }
  if (sumRows.length) {
    sumPanel.appendChild(el("div", "divider"));
    const sumKv = el("div", "kv-list");
    for (const [k, v] of sumRows) {
      const r = el("div", "kv-row");
      r.appendChild(el("span", "kv-k", k));
      r.appendChild(el("span", "kv-v", v));
      sumKv.appendChild(r);
    }
    sumPanel.appendChild(sumKv);
  }

  clear(quotaPanel);
  const quota = getQuota(data);
  if (quota && quota.rows.length) {
    setVisible(quotaPanel, true);
    quotaPanel.appendChild(makePanelHead("sparkle", quota.title || "Quota", timeSpan(quota.fetched_at)));
    const qList = el("div", "kv-list");
    for (const q of quota.rows) {
      const block = el("div", "bar-block");
      const head = el("div", "bar-head");
      const plan = String(q.plan || "").trim();
      const label = String(q.label || "");
      const hasPrefix = !plan || label.startsWith(plan);
      head.appendChild(el("span", null, hasPrefix ? label : `${plan} · ${label}`));
      const right = el("span", "muted");
      right.appendChild(el("span", pctTone(q.used_pct, 70, 90), `${q.used_pct}%`));
      if (q.resets_at) {
        right.appendChild(el("span", null, " · "));
        right.appendChild(timeSpan(q.resets_at));
      }
      head.appendChild(right);
      block.appendChild(head);
      block.appendChild(makeBar(q.used_pct, pctTone(q.used_pct, 70, 90)));
      qList.appendChild(block);
    }
    quotaPanel.appendChild(qList);
  } else {
    setVisible(quotaPanel, false);
  }

  clear(linksPanel);
  const links = data.links || [];
  if (links.length) {
    setVisible(linksPanel, true);
    linksPanel.appendChild(makePanelHead("link", "Links"));
    const lGrid = el("div", "links-grid");
    for (const lnk of links) {
      lGrid.appendChild(makeExtLink("link-tile", lnk.name, lnk.url));
    }
    linksPanel.appendChild(lGrid);
  } else {
    setVisible(linksPanel, false);
  }
}

function renderServices(data) {
  const sec = document.getElementById("sec-services");
  clear(sec);
  const ctrs = data.services?.containers || [];
  const urls = data.services?.urls || [];
  sec.appendChild(makePanelHead("services", enabledRoutes.get("services")?.label || "Services", el("span", "panel-meta", `${ctrs.length} containers · ${urls.length} URLs`)));

  const byCt = new Map();
  for (const c of ctrs) {
    const key = c.ct || "host";
    if (!byCt.has(key)) byCt.set(key, []);
    byCt.get(key).push(c);
  }

  for (const [ct, list] of byCt) {
    const running = list.filter(isContainerUp).length;
    const sub = el("div", "sub-heading");
    sub.appendChild(el("span", null, ct));
    sub.appendChild(el("span", null, `${running}/${list.length} up`));
    sec.appendChild(sub);

    const grid = el("div", "tile-grid-auto");
    for (const c of list) {
      const row = el("div", "item-row");
      const main = el("div", "item-main");
      main.appendChild(makeDot(containerTone(c)));
      const info = el("div", "item-text");
      const nm = el("div", "item-name", c.name);
      nm.title = `${c.image}\n${c.status}`;
      const st = el("div", "item-sub", c.status || c.state);
      info.appendChild(nm);
      info.appendChild(st);
      main.appendChild(info);
      row.appendChild(main);
      grid.appendChild(row);
    }
    sec.appendChild(grid);
  }

  if (urls.length) {
    const sub = el("div", "sub-heading");
    sub.appendChild(el("span", null, "Endpoints"));
    sub.appendChild(el("span", null, `${urls.filter((u) => u.ok).length}/${urls.length} ok`));
    sec.appendChild(sub);

    const list = el("div", "row-list");
    for (const u of urls) {
      const row = el("div", "item-row");
      const left = el("div", "item-main");
      left.appendChild(makeDot(u.ok ? "good" : "bad"));
      left.appendChild(makeExtLink("item-name", u.name, u.url));
      left.appendChild(el("span", "badge", u.scope || "lan"));
      row.appendChild(left);

      const right = el("div", "item-right");
      right.appendChild(el("span", u.ok ? "good" : "bad", u.code ?? "err"));
      right.appendChild(el("span", "muted", `${u.ms} ms`));
      row.appendChild(right);
      list.appendChild(row);
    }
    sec.appendChild(list);
  } else if (!ctrs.length) {
    sec.appendChild(el("div", "muted", "No services configured"));
  }
}

function renderStorage(data) {
  const sec = document.getElementById("sec-storage");
  clear(sec);
  const st = data.storage || {};
  sec.appendChild(makePanelHead("storage", enabledRoutes.get("storage")?.label || "Storage"));

  const disks = st.disks || [];
  const pvesm = st.pvesm || [];
  const lvs = st.lvs || [];

  if (disks.length) {
    sec.appendChild(el("div", "sub-heading", "Disks & Partitions"));
    const diskGrid = el("div", "row-list");
    for (const d of disks) {
      const tile = el("div", "tile");
      const head = el("div", "kv-row");
      const title = el("span", "item-name", `${d.name}${d.model ? ` · ${d.model}` : ""}`);
      const meta = el("span", "muted", `${fmtGiB(d.size)} · ${d.rota ? "HDD" : "SSD"}`);
      head.appendChild(title);
      head.appendChild(meta);
      tile.appendChild(head);

      if ((d.parts || []).length) {
        const tree = el("div", "tree-parts");
        for (const p of d.parts) {
          const pr = el("div", "tree-part");
          pr.appendChild(el("span", null, `${p.name} (${p.fstype || "raw"}${p.mount ? ` · ${p.mount}` : ""})`));
          pr.appendChild(el("span", null, fmtGiB(p.size)));
          tree.appendChild(pr);
        }
        tile.appendChild(tree);
      }
      diskGrid.appendChild(tile);
    }
    sec.appendChild(diskGrid);
  }

  if (pvesm.length) {
    sec.appendChild(el("div", "sub-heading", "Storage Pools"));
    const poolGrid = el("div", "tile-grid-2");
    for (const p of pvesm) {
      const tile = el("div", "tile bar-block");
      const head = el("div", "bar-head");
      head.appendChild(el("span", "item-name", `${p.name} (${p.type})`));
      head.appendChild(el("span", pctTone(p.pct), `${p.pct}%`));
      tile.appendChild(head);
      tile.appendChild(makeBar(p.pct, pctTone(p.pct)));
      tile.appendChild(el("div", "item-sub", `${fmtGiB(p.used)} used / ${fmtGiB(p.total)} (${p.status})`));
      poolGrid.appendChild(tile);
    }
    sec.appendChild(poolGrid);
  }

  const guestMap = new Map((data.host?.guests || []).map((g) => [g.vmid, g.name]));
  if (lvs.length) {
    sec.appendChild(el("div", "sub-heading", "Thin Volumes"));
    const lvGrid = el("div", "tile-grid-auto");
    for (const lv of lvs) {
      const tile = el("div", "tile bar-block");
      const who = lv.vmid ? `${guestMap.get(lv.vmid) || `CT ${lv.vmid}`} · ${lv.lv}` : lv.lv;
      const head = el("div", "bar-head");
      const nameEl = el("span", "item-name", who);
      nameEl.title = `${lv.vg}/${lv.lv}`;
      head.appendChild(nameEl);
      head.appendChild(el("span", "muted", fmtGiB(lv.size)));
      tile.appendChild(head);
      if (lv.data_pct !== null && lv.data_pct !== undefined) {
        tile.appendChild(makeBar(lv.data_pct, pctTone(lv.data_pct)));
        tile.appendChild(el("div", "item-sub", `${lv.data_pct}% allocated`));
      } else {
        tile.appendChild(el("div", "item-sub", lv.pool ? `pool: ${lv.pool}` : lv.vg));
      }
      lvGrid.appendChild(tile);
    }
    sec.appendChild(lvGrid);
  }

  if (!disks.length && !pvesm.length && !lvs.length) {
    sec.appendChild(el("div", "muted", "No storage data"));
  }
}

function renderSkillsList(all) {
  const body = document.getElementById("skills-body");
  if (!body) return;
  clear(body);
  const q = skillQuery.trim().toLowerCase();
  const filtered = (all || []).filter((s) =>
    !q || `${s.name} ${s.category} ${s.description}`.toLowerCase().includes(q)
  );
  const groups = new Map();
  for (const s of filtered) {
    const cat = s.category || "general";
    if (!groups.has(cat)) groups.set(cat, []);
    groups.get(cat).push(s);
  }
  for (const [cat, items] of groups) {
    const sub = el("div", "sub-heading");
    sub.appendChild(el("span", null, cat));
    sub.appendChild(el("span", null, `${items.length}`));
    body.appendChild(sub);

    const grid = el("div", "tile-grid-auto");
    for (const s of items) {
      const tile = el("div", "tile");
      tile.appendChild(el("div", "item-name", s.name));
      tile.appendChild(el("div", "item-sub", s.description || "No description"));
      grid.appendChild(tile);
    }
    body.appendChild(grid);
  }
  if (!filtered.length) body.appendChild(el("div", "muted", "No matching skills"));
}

function renderSkills(data) {
  const sec = document.getElementById("sec-skills");
  const all = getSkills(data);
  let meta = document.getElementById("skills-meta");
  if (!meta) {
    clear(sec);
    meta = el("span", "panel-meta");
    meta.id = "skills-meta";
    const search = el("input", "input-compact");
    search.id = "skills-search";
    search.type = "search";
    search.placeholder = "Search skills";
    search.value = skillQuery;
    search.setAttribute("aria-label", "Search skills");
    search.addEventListener("input", () => {
      skillQuery = search.value;
      renderSkillsList(getSkills(lastData));
    });

    const right = el("div", "log-controls");
    right.appendChild(meta);
    right.appendChild(search);
    sec.appendChild(makePanelHead("sparkle", enabledRoutes.get("skills")?.label || "Skills", right));

    const body = el("div");
    body.id = "skills-body";
    sec.appendChild(body);
  }
  meta.textContent = `${all.length} total`;
  renderSkillsList(all);
}

function renderJobs(data) {
  const sec = document.getElementById("sec-jobs");
  for (const d of sec.querySelectorAll("details[id]")) {
    detailsState.set(d.id, d.open);
  }
  clear(sec);
  const jobs = getJobs(data);
  const active = jobs.filter((j) => j.enabled && j.state !== "paused");
  const paused = jobs.filter((j) => !j.enabled || j.state === "paused");
  sec.appendChild(makePanelHead("jobs", enabledRoutes.get("jobs")?.label || "Jobs", el("span", "panel-meta", `${active.length} active`)));

  const buildTable = (rows, mutedRows) => {
    const tbl = el("table", "tbl");
    const thead = el("thead");
    const hr = el("tr");
    for (const h of ["Job", "Schedule", "Last Run", "Status"]) hr.appendChild(el("th", null, h));
    thead.appendChild(hr);
    tbl.appendChild(thead);

    const tbody = el("tbody");
    for (const j of rows) {
      const tr = el("tr", mutedRows ? "job-paused" : "");
      const tdName = el("td", null, j.name);
      const tdSched = el("td", "muted", j.schedule || "--");
      const tdLast = el("td");
      tdLast.appendChild(timeSpan(j.last_run_at));
      const tdSt = el("td");
      const tone = mutedRows ? "" : (j.last_status === "ok" && !j.failure_streak ? "good" : (j.last_status ? "bad" : "warn"));
      tdSt.appendChild(makeDot(tone));
      tdSt.appendChild(el("span", "muted", ` ${j.last_status || j.state || "--"}`));
      tr.append(tdName, tdSched, tdLast, tdSt);
      tbody.appendChild(tr);
    }
    tbl.appendChild(tbody);
    return tbl;
  };

  if (active.length) sec.appendChild(buildTable(active, false));
  else sec.appendChild(el("div", "muted", "No active jobs"));

  if (paused.length) {
    const det = el("details", "fold");
    det.id = "jobs-paused";
    det.open = Boolean(detailsState.get(det.id));
    det.addEventListener("toggle", () => {
      detailsState.set(det.id, det.open);
    });
    det.appendChild(el("summary", null, `Paused jobs (${paused.length})`));
    det.appendChild(buildTable(paused, true));
    sec.appendChild(det);
  }
}

function renderCI(data) {
  const sec = document.getElementById("sec-ci");
  clear(sec);
  const ci = getCI(data);
  const repos = ci.repos || [];
  sec.appendChild(makePanelHead("ci", enabledRoutes.get("ci")?.label || "CI", timeSpan(ci.fetched_at)));

  if (!repos.length) {
    sec.appendChild(el("div", "muted", "No workflow runs found"));
    return;
  }

  const list = el("div", "row-list");
  for (const r of repos) {
    const row = el("div", "item-row");
    const left = el("div", "item-main");
    const tone = r.conclusion === "success" ? "good" : (r.conclusion === "failure" || r.conclusion === "cancelled" ? "bad" : "warn");
    left.appendChild(makeDot(tone));
    left.appendChild(makeExtLink("item-name", r.repo, r.run_url || r.url));
    left.appendChild(el("span", "badge", r.branch || "main"));
    left.appendChild(el("span", "item-sub", r.workflow || ""));
    row.appendChild(left);

    const right = el("div", "item-right");
    right.appendChild(el("span", tone, r.conclusion || r.status || "--"));
    right.appendChild(timeSpan(r.updated_at));
    row.appendChild(right);
    list.appendChild(row);
  }
  sec.appendChild(list);
}

function renderBackups(data) {
  const sec = document.getElementById("sec-backups");
  clear(sec);
  const items = data.backups?.items || [];
  sec.appendChild(makePanelHead("backups", enabledRoutes.get("backups")?.label || "Backups"));

  const list = el("div", "row-list");
  for (const b of items) {
    const row = el("div", "item-row");
    const tone = b.ok ? "good" : "bad";
    const ageTone = backupTone(b.age_h);
    const left = el("div", "item-main");
    left.appendChild(makeDot(tone));
    const info = el("div", "item-text");
    info.appendChild(el("div", "item-name", b.name));
    info.appendChild(el("div", "item-sub", `${b.newest || "--"}${b.size ? ` · ${fmtGiB(b.size)}` : ""}`));
    left.appendChild(info);
    row.appendChild(left);

    const right = el("div", "item-right");
    const ageEl = el("span", ageTone, b.age_h !== null && b.age_h !== undefined ? `${b.age_h} h ago` : "--");
    if (b.newest_at) ageEl.title = b.newest_at;
    const offEl = el("span", "badge", "off-site: ");
    offEl.appendChild(el("span", b.offsite ? "good" : "bad", b.offsite ? "yes" : "no"));
    if (b.offsite_at) offEl.title = b.offsite_at;
    right.appendChild(ageEl);
    right.appendChild(offEl);
    row.appendChild(right);
    list.appendChild(row);
  }

  const restic = data.backups?.restic;
  if (restic?.configured) {
    const row = el("div", "item-row");
    const left = el("div", "item-main");
    left.appendChild(makeDot(restic.ok ? "good" : "bad"));
    const info = el("div", "item-text");
    info.appendChild(el("div", "item-name", "Restic"));
    const subEl = el("div", "item-sub", restic.last_ok ? `last ok ${relTime(restic.last_ok)}` : "no successful run");
    if (restic.last_ok) subEl.title = restic.last_ok;
    info.appendChild(subEl);
    left.appendChild(info);
    row.appendChild(left);

    const right = el("div", "item-right");
    const runEl = timeSpan(restic.last_run);
    runEl.className = restic.ok ? "muted" : "bad";
    right.appendChild(runEl);
    const resLabel = restic.result || (restic.ok ? "OK" : "FAIL");
    const resTone = restic.result === "OK" && restic.ok ? "good" : "bad";
    right.appendChild(el("span", resTone, resLabel));
    row.appendChild(right);
    list.appendChild(row);
  }
  if (list.childElementCount) {
    sec.appendChild(list);
  } else {
    sec.appendChild(el("div", "muted", "No backups configured"));
  }

  if (restic && !restic.configured && restic.note) {
    sec.appendChild(el("div", "restic-note", `Restic: ${restic.note}`));
  }
}

function buildProblems(data) {
  const problems = [];
  const genT = shortTime(data.generated_at);

  for (const err of data.collector?.errors || []) {
    problems.push({ kind: "collector", tone: "warn", time: genT, msg: `Collector: ${err}` });
  }
  for (const c of data.services?.containers || []) {
    if (!isContainerUp(c)) {
      problems.push({ kind: "service", tone: "bad", time: genT, msg: `${c.ct}/${c.name}: ${c.status || c.state}` });
    }
  }
  for (const u of data.services?.urls || []) {
    if (!u.ok) {
      problems.push({ kind: "service", tone: "bad", time: genT, msg: `URL down: ${u.name} (${u.code ?? "timeout"})` });
    }
  }
  for (const j of getJobs(data)) {
    if (j.enabled && j.state !== "paused" && ((j.last_status && j.last_status !== "ok") || j.failure_streak > 0)) {
      problems.push({ kind: "job", tone: "bad", time: shortTime(j.last_run_at), msg: `Job failed: ${j.name} (${j.last_status || "error"})` });
    }
  }
  for (const r of getCI(data).repos || []) {
    if (r.conclusion && r.conclusion !== "success" && r.conclusion !== "skipped") {
      problems.push({ kind: "ci", tone: "bad", time: shortTime(r.updated_at), msg: `CI ${r.conclusion}: ${r.repo} (${r.workflow || "workflow"})` });
    }
  }
  for (const b of data.backups?.items || []) {
    if ((b.age_h !== null && b.age_h !== undefined && b.age_h >= 30) || !b.ok) {
      const tone = backupTone(b.age_h);
      const ageTxt = b.age_h !== null && b.age_h !== undefined ? `${b.age_h} h old` : "missing";
      problems.push({ kind: "backup", tone: tone === "good" ? "warn" : tone, time: shortTime(b.newest_at), msg: `Backup ${b.name}: ${ageTxt}${b.offsite ? "" : ", no off-site"}` });
    }
  }
  return problems;
}

function renderLog(data) {
  const logTitle = document.querySelector("#sec-log .panel-title");
  if (logTitle) logTitle.textContent = enabledRoutes.get("log")?.label || "Log";

  const list = document.getElementById("log-list");
  clear(list);
  if (!data) {
    const row = el("div", "log-entry");
    row.appendChild(makeDot("warn"));
    row.appendChild(el("span", "log-msg", "Waiting for data.json..."));
    list.appendChild(row);
    return;
  }

  const q = document.getElementById("log-search").value.trim().toLowerCase();
  const kind = document.getElementById("log-filter").value;
  const problems = buildProblems(data).filter((p) =>
    (kind === "all" || p.kind === kind) && (!q || p.msg.toLowerCase().includes(q))
  );

  if (!problems.length) {
    const row = el("div", "log-entry");
    row.appendChild(makeDot("good"));
    row.appendChild(el("span", "log-time", shortTime(data.generated_at)));
    row.appendChild(el("span", "log-msg", "All quiet in the homelab"));
    list.appendChild(row);
    return;
  }

  for (const p of problems) {
    const row = el("div", "log-entry");
    row.appendChild(el("span", "log-time", p.time));
    row.appendChild(makeDot(p.tone));
    row.appendChild(el("span", "log-msg", p.msg));
    list.appendChild(row);
  }
}

function renderAll(data, isStale) {
  if (data) applyUiConfig(data);
  renderTitleBar(data, isStale);
  if (!data) {
    renderLog(null);
    return;
  }
  if (enabledRoutes.has("overview")) renderOverview(data);
  if (enabledRoutes.has("services")) renderServices(data);
  if (enabledRoutes.has("storage")) renderStorage(data);
  if (enabledRoutes.has("skills")) renderSkills(data);
  if (enabledRoutes.has("jobs")) renderJobs(data);
  if (enabledRoutes.has("ci")) renderCI(data);
  if (enabledRoutes.has("backups")) renderBackups(data);
  if (enabledRoutes.has("log")) renderLog(data);
}

async function fetchJsonPayload() {
  if (!IS_DEMO) {
    const resp = await fetch("data.json", { cache: "no-store" });
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    return resp.json();
  }
  for (const url of ["../demo/data.json", "demo/data.json"]) {
    const resp = await fetch(url, { cache: "no-store" });
    if (resp.ok) return resp.json();
  }
  throw new Error("Demo data not found");
}

function scheduleRefresh() {
  if (refreshTimer !== null) clearTimeout(refreshTimer);
  refreshTimer = setTimeout(fetchData, refreshMs);
}

async function fetchData() {
  try {
    const data = await fetchJsonPayload();
    lastData = data;
    const genMs = Date.parse(data.generated_at);
    const isStale = !IS_DEMO && (Number.isNaN(genMs) || (Date.now() - genMs) > staleMs);
    renderAll(data, isStale);
  } catch (_err) {
    renderAll(lastData, !IS_DEMO);
  } finally {
    scheduleRefresh();
  }
}

function parseRoute(hash) {
  const cleaned = String(hash || "")
    .replace(/^#\/?/, "")
    .replace(/\/+$/, "")
    .trim()
    .toLowerCase();
  if (enabledRoutes.has(cleaned)) return cleaned;
  return enabledRoutes.keys().next().value || "overview";
}

function applyRoute(route) {
  const fallback = enabledRoutes.keys().next().value || "overview";
  const activeRoute = enabledRoutes.has(route) ? route : fallback;
  currentRoute = activeRoute;
  const canonicalHash = `#/${activeRoute}`;
  if (window.location.hash !== canonicalHash) {
    try {
      window.history.replaceState(null, "", canonicalHash);
    } catch (_err) {
      window.location.hash = canonicalHash;
    }
  }

  const meta = enabledRoutes.get(activeRoute) || PAGE_DEFS.overview;
  const targetId = meta.target;
  const sections = document.querySelectorAll(".page-section");
  for (const sec of sections) {
    const isActive = sec.id === targetId;
    setVisible(sec, isActive);
  }

  const buttons = document.querySelectorAll(".nav-btn");
  for (const btn of buttons) {
    const isActive = btn.dataset.route === activeRoute || btn.dataset.target === targetId;
    btn.classList.toggle("active", isActive);
    if (isActive) {
      btn.setAttribute("aria-current", "page");
      if (typeof btn.scrollIntoView === "function") {
        btn.scrollIntoView({ block: "nearest", inline: "nearest" });
      }
    } else {
      btn.removeAttribute("aria-current");
    }
  }

  document.title = `${appTitle} · ${meta.label}`;
  const mainScroll = document.getElementById("main-scroll");
  if (mainScroll) mainScroll.scrollTop = 0;
  window.scrollTo(0, 0);
}

function syncRouteFromHash() {
  applyRoute(parseRoute(window.location.hash));
}

function setupNav() {
  window.addEventListener("hashchange", syncRouteFromHash);
  syncRouteFromHash();
  document.getElementById("log-search").addEventListener("input", () => renderLog(lastData));
  document.getElementById("log-filter").addEventListener("change", () => renderLog(lastData));
}

function renderDesktopEmpty(configured, errorMsg) {
  const updEl = document.getElementById("updated-at");
  const staleEl = document.getElementById("stale-chip");
  if (updEl) {
    updEl.textContent = configured ? "Fetch error" : "Not configured";
    updEl.title = errorMsg || "";
  }
  if (staleEl) setVisible(staleEl, Boolean(configured && errorMsg));

  const hostPanel = document.getElementById("ov-host");
  const sumPanel = document.getElementById("ov-summary");
  const quotaPanel = document.getElementById("ov-quota");
  const linksPanel = document.getElementById("ov-links");
  if (quotaPanel) setVisible(quotaPanel, false);
  if (linksPanel) setVisible(linksPanel, false);

  if (hostPanel) {
    clear(hostPanel);
    hostPanel.appendChild(makePanelHead("host", configured ? "Connection Error" : "Setup Required"));
    const wrap = el("div", "empty-cta");
    wrap.appendChild(
      el(
        "div",
        "panel-meta",
        configured
          ? (errorMsg || "Unable to reach the configured data.json URL.")
          : "Enter your Homelab Hub data.json URL in Settings to start monitoring."
      )
    );
    const btn = el("button", "btn btn-primary", "Open Settings");
    btn.type = "button";
    btn.addEventListener("click", () => openSettingsModal());
    wrap.appendChild(btn);
    hostPanel.appendChild(wrap);
  }
  if (sumPanel) {
    clear(sumPanel);
    sumPanel.appendChild(makePanelHead("pulse", "Status"));
    sumPanel.appendChild(el("div", "panel-meta", configured ? "Waiting for next poll..." : "No URL configured."));
  }
}

function applyDesktopSnapshot(snapshot) {
  if (!snapshot) return;
  if (snapshot.data) {
    lastData = snapshot.data;
    const genMs = Date.parse(snapshot.data.generated_at);
    const hasGen = !Number.isNaN(genMs);
    const isStale = Boolean(snapshot.error) || !hasGen || (Date.now() - genMs) > staleMs;
    renderAll(snapshot.data, isStale);
    if (snapshot.error) {
      const updEl = document.getElementById("updated-at");
      if (updEl) updEl.title = snapshot.error;
    }
    return;
  }
  renderAll(null, Boolean(snapshot.configured && snapshot.error));
  renderDesktopEmpty(Boolean(snapshot.configured), snapshot.error || "");
}

function setModalStatus(msg, tone) {
  const elStatus = document.getElementById("settings-status");
  if (!elStatus) return;
  if (!msg) {
    elStatus.textContent = "";
    elStatus.className = "modal-status hidden";
    elStatus.hidden = true;
    return;
  }
  elStatus.textContent = msg;
  elStatus.className = `modal-status ${tone ? `status-${tone}` : ""}`.trim();
  elStatus.hidden = false;
}

function readSettingsForm() {
  const rawInterval = Number(document.getElementById("set-interval").value);
  const pollInterval = Number.isFinite(rawInterval)
    ? Math.max(10, Math.min(3600, Math.round(rawInterval)))
    : 60;
  return {
    data_url: document.getElementById("set-url").value.trim(),
    username: document.getElementById("set-user").value.trim(),
    new_password: document.getElementById("set-pass").value,
    clear_password: document.getElementById("set-clear-pass").checked,
    poll_interval_s: pollInterval,
    notify_on_down: document.getElementById("set-notify").checked,
    close_to_tray: document.getElementById("set-tray").checked,
    accept_invalid_certs: document.getElementById("set-insecure").checked,
  };
}

async function updateAuthWarning() {
  const warn = document.getElementById("settings-warning");
  if (!warn) return;
  let insecure = false;
  try {
    insecure = Boolean(await TAURI.core.invoke("check_insecure_auth", { input: readSettingsForm() }));
  } catch (err) {
    insecure = false;
  }
  setVisible(warn, insecure);
}

function setModalBusy(busy) {
  for (const id of ["settings-test", "settings-save", "settings-cancel"]) {
    const btn = document.getElementById(id);
    if (btn) btn.disabled = busy;
  }
}

async function openSettingsModal() {
  if (!IS_DESKTOP) return;
  const modal = document.getElementById("settings-modal");
  if (!modal) return;
  setModalStatus("", "");
  try {
    const s = await TAURI.core.invoke("get_settings");
    document.getElementById("set-url").value = s.data_url || "";
    document.getElementById("set-user").value = s.username || "";
    const passInput = document.getElementById("set-pass");
    passInput.value = "";
    passInput.placeholder = s.has_password ? "saved (leave blank to keep)" : "optional";
    const clearRow = document.getElementById("clear-pass-row");
    const clearChk = document.getElementById("set-clear-pass");
    clearChk.checked = false;
    setVisible(clearRow, Boolean(s.has_password));
    document.getElementById("set-interval").value = String(s.poll_interval_s || 60);
    document.getElementById("set-notify").checked = Boolean(s.notify_on_down);
    document.getElementById("set-tray").checked = Boolean(s.close_to_tray);
    document.getElementById("set-insecure").checked = Boolean(s.accept_invalid_certs);
  } catch (err) {
    setModalStatus(String(err), "bad");
  }
  setVisible(modal, true);
  updateAuthWarning();
  document.getElementById("set-url").focus();
}

function closeSettingsModal() {
  const modal = document.getElementById("settings-modal");
  setVisible(modal, false);
}

function setupDesktopControls() {
  document.body.classList.add("desktop-mode");
  const refreshBtn = document.getElementById("refresh-btn");
  const settingsBtn = document.getElementById("settings-btn");
  setVisible(refreshBtn, true);
  setVisible(settingsBtn, true);

  if (refreshBtn) {
    refreshBtn.addEventListener("click", async () => {
      refreshBtn.classList.add("spinning");
      refreshBtn.disabled = true;
      try {
        const snap = await TAURI.core.invoke("refresh_now");
        applyDesktopSnapshot(snap);
      } finally {
        refreshBtn.classList.remove("spinning");
        refreshBtn.disabled = false;
      }
    });
  }

  if (settingsBtn) settingsBtn.addEventListener("click", () => openSettingsModal());
  document.getElementById("settings-close")?.addEventListener("click", closeSettingsModal);
  document.getElementById("settings-cancel")?.addEventListener("click", closeSettingsModal);

  const modal = document.getElementById("settings-modal");
  modal?.addEventListener("click", (ev) => {
    if (ev.target === modal) closeSettingsModal();
  });
  window.addEventListener("keydown", (ev) => {
    if (ev.key === "Escape" && modal && !modal.hidden) closeSettingsModal();
  });

  for (const id of ["set-url", "set-user", "set-pass", "set-clear-pass"]) {
    document.getElementById(id)?.addEventListener("input", updateAuthWarning);
  }

  document.getElementById("settings-test")?.addEventListener("click", async () => {
    setModalBusy(true);
    setModalStatus("Testing connection...", "");
    try {
      const msg = await TAURI.core.invoke("test_connection", { input: readSettingsForm() });
      setModalStatus(msg, "good");
    } catch (err) {
      setModalStatus(String(err), "bad");
    } finally {
      setModalBusy(false);
    }
  });

  document.getElementById("settings-form")?.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    setModalBusy(true);
    setModalStatus("Saving...", "");
    try {
      await TAURI.core.invoke("save_settings", { input: readSettingsForm() });
      closeSettingsModal();
    } catch (err) {
      setModalStatus(String(err), "bad");
    } finally {
      setModalBusy(false);
    }
  });
}

async function initDesktop() {
  setupDesktopControls();
  if (TAURI.event && typeof TAURI.event.listen === "function") {
    await TAURI.event.listen("hub://data-updated", (ev) => applyDesktopSnapshot(ev.payload));
    await TAURI.event.listen("hub://open-settings", () => openSettingsModal());
  }
  try {
    const snap = await TAURI.core.invoke("get_snapshot");
    applyDesktopSnapshot(snap);
    if (!snap.configured && !snap.data) {
      openSettingsModal();
    }
  } catch (err) {
    renderDesktopEmpty(true, String(err));
  }
}

setupNav();
if (IS_DESKTOP) {
  initDesktop();
} else {
  fetchData();
}
