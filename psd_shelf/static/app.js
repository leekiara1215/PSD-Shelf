"use strict";

const byId = id => document.getElementById(id);
const stage = byId("stage");
const backgrounds = byId("board-backgrounds");
const labels = byId("board-labels");
const documentList = byId("documents");
const details = byId("details");
const picker = byId("folder-picker");
const viewer = OpenSeadragon({
  element: byId("viewer"),
  showNavigationControl: false,
  preserveViewport: true,
  drawer: "canvas",
  animationTime: 0.20,
  blendTime: 0.06,
  imageLoaderLimit: 4,
  maxImageCacheCount: 80,
  timeout: 15000,
  maxTilesPerFrame: 2,
  visibilityRatio: 0,
  constrainDuringPan: false,
  minZoomImageRatio: 0.05,
  maxZoomPixelRatio: 2,
  gestureSettingsMouse: { clickToZoom: false, dblClickToZoom: true, scrollToZoom: true },
});

const UNIT = 1000;
const codecNames = ["RAW", "RLE", "ZIP", "ZIP + 预测"];
let documents = [];
let boards = [];
let selection = null;
let selectedBoard = null;
let totalBounds = null;
let folder = "";
let generation = 0;
let frame = 0;
let requestTimer;
let noticeTimer;
let scanning = false;
let pollBusy = false;
let pickerDirectory = null;
let pickerRequest = 0;
const requested = new Set();

function displayBytes(size) {
  if (size >= 1024 ** 3) return (size / 1024 ** 3).toFixed(2) + " GiB";
  if (size >= 1024 ** 2) return (size / 1024 ** 2).toFixed(1) + " MiB";
  return Math.max(1, Math.round(size / 1024)) + " KiB";
}

async function api(url, data) {
  const response = await fetch(url, data === undefined ? {} : {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(data),
  });
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || "请求失败");
  return result;
}

function notice(text) {
  const element = byId("notice");
  element.textContent = text;
  element.hidden = !text;
  clearTimeout(noticeTimer);
  if (text) noticeTimer = setTimeout(() => { element.hidden = true; }, 8500);
}

function boundsFor(items) {
  let bounds = null;
  for (const board of items) bounds = bounds ? bounds.union(board.bounds) : board.bounds.clone();
  return bounds;
}

function showBounds(rect, instant = false) {
  if (!rect) return;
  const canvasWidth = stage.clientWidth || 1;
  const padding = 32 / canvasWidth;
  const zoomOut = Math.max(padding, Math.max(rect.width, rect.height) * 0.04);
  const expanded = new OpenSeadragon.Rect(
    rect.x - zoomOut, rect.y - zoomOut, rect.width + 2 * zoomOut, rect.height + 2 * zoomOut,
  );
  viewer.viewport.fitBounds(expanded, instant);
  scheduleFrame();
  scheduleVisible();
}

function createBoard(doc, record, index, x, y) {
  const background = document.createElement("div");
  const label = document.createElement("div");
  const status = document.createElement("div");
  background.className = "artboard-background";
  label.className = "artboard-title";
  label.textContent = record.name === "整张文档" ? doc.name.split("/").pop() : record.name;
  status.className = "artboard-status";
  backgrounds.append(background);
  labels.append(label, status);
  return {
    doc, record, index, background, label, status, item: null, pending: false, failed: false,
    bounds: new OpenSeadragon.Rect(x / UNIT, y / UNIT, record.width / UNIT, record.height / UNIT),
    firstTileAt: null, overviewAt: null,
  };
}

function arrange() {
  const groups = documents.filter(doc => doc.boards.length).map(doc => {
    const x = Math.min(...doc.boards.map(board => board.x));
    const y = Math.min(...doc.boards.map(board => board.y));
    const right = Math.max(...doc.boards.map(board => board.x + board.width));
    const bottom = Math.max(...doc.boards.map(board => board.y + board.height));
    return { doc, x, y, width: right - x, height: bottom - y };
  });
  const sortedWidths = groups.map(group => group.width).sort((a, b) => a - b);
  const typical = sortedWidths[Math.floor(sortedWidths.length / 2)] || 1000;
  const wrapWidth = typical * 3;
  const gutter = Math.max(160, Math.min(typical / 6, 2500));
  let cursorX = 0;
  let cursorY = 0;
  let rowHeight = 0;
  for (const group of groups) {
    if (cursorX && cursorX + group.width > wrapWidth) {
      cursorX = 0;
      cursorY += rowHeight + gutter;
      rowHeight = 0;
    }
    group.doc.items = group.doc.boards.map((record, index) => createBoard(
      group.doc, record, index, cursorX + record.x - group.x, cursorY + record.y - group.y,
    ));
    boards.push(...group.doc.items);
    cursorX += group.width + gutter;
    rowHeight = Math.max(rowHeight, group.height);
  }
}

function setCatalog(catalog) {
  generation += 1;
  viewer.close();
  backgrounds.replaceChildren();
  labels.replaceChildren();
  boards = [];
  documents = catalog.documents;
  requested.clear();
  folder = catalog.folder;
  byId("folder").value = folder;
  arrange();
  totalBounds = boundsFor(boards);
  selection = documents.find(doc => doc.boards.length) || documents[0] || null;
  selectedBoard = null;
  byId("empty").hidden = boards.length !== 0;
  byId("empty").querySelector("h2").textContent = folder ? "这个文件夹没有可排列的画板" : "打开设计文件夹";
  byId("empty").querySelector("p").textContent = folder ? "可以查看左侧文件状态，或选取另一个文件夹。" : "把 PSD 和 PSB 的画板放在一张画布上浏览。";
  byId("counts").textContent = folder ? `${documents.length} 个文件 · ${boards.length} 个画板` : "";
  renderList();
  renderDetails();
  if (totalBounds) {
    showBounds(totalBounds, true);
    syncVisible();
  }
}

function renderList() {
  const list = document.createDocumentFragment();
  for (const doc of documents) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "doc-item";
    button.title = doc.name;
    button.setAttribute("aria-pressed", String(doc === selection));
    const icon = document.createElement("span");
    icon.className = "preview-icon";
    icon.textContent = doc.version === 2 ? "PSB" : "PSD";
    if (doc.thumbnail) {
      const image = document.createElement("img");
      image.src = "/thumbnail/" + doc.id;
      image.alt = "";
      image.loading = "lazy";
      image.addEventListener("error", () => image.remove());
      icon.replaceChildren(image);
    }
    const caption = document.createElement("span");
    const name = document.createElement("span");
    name.className = "doc-name";
    name.textContent = doc.name.split("/").pop();
    const meta = document.createElement("span");
    meta.className = "doc-meta";
    meta.textContent = doc.size ? `${doc.boards.length} 个画板 · ${displayBytes(doc.size)}` : phaseLabel(doc.status);
    caption.append(name, meta);
    button.append(icon, caption);
    button.addEventListener("click", () => selectDocument(doc));
    list.append(button);
    if (doc === selection && doc.items?.length) {
      const group = document.createElement("div");
      group.className = "board-list";
      for (const item of doc.items) {
        const target = document.createElement("button");
        target.type = "button";
        target.textContent = item.record.name;
        target.title = item.record.name;
        target.addEventListener("click", () => selectDocument(doc, item));
        group.append(target);
      }
      list.append(group);
    }
  }
  documentList.replaceChildren(list);
}

function selectDocument(doc, board = null) {
  const changed = selection !== doc;
  selection = doc;
  selectedBoard = board;
  if (changed) renderList();
  renderDetails();
  if (doc.items) showBounds(board ? board.bounds : boundsFor(doc.items));
  requestPreparation(doc);
}

function phaseLabel(status) {
  if (status.phase === "preparing") return `正在解码 ${Math.floor((status.progress || 0) * 100)}%`;
  if (status.phase === "queued") return "等待后台解码";
  if (status.phase === "waiting") return "进入视口后准备预览";
  if (status.phase === "ready") return "预览可用";
  return status.message || "预览不可用";
}

function renderDetails() {
  details.replaceChildren();
  if (!selection) {
    details.textContent = "选择一个文件查看预览状态";
    return;
  }
  const doc = selection;
  const stat = doc.status;
  const summary = document.createElement("div");
  summary.textContent = doc.width
    ? (selectedBoard ? `${selectedBoard.record.width} × ${selectedBoard.record.height} px · ` : `${doc.width} × ${doc.height} px · `) +
      `${doc.depth} 位 · ${codecNames[doc.compression] || "无合成图"}`
    : doc.name;
  const line = document.createElement("strong");
  line.textContent = phaseLabel(stat);
  details.append(summary, line);
  if (stat.phase === "preparing") {
    const bar = document.createElement("progress");
    bar.max = 1;
    bar.value = stat.progress || 0;
    bar.setAttribute("aria-label", "解码进度");
    details.append(bar);
  }
  if (stat.peakRss) {
    const measurement = document.createElement("div");
    measurement.textContent = `冷解码 ${stat.seconds.toFixed(2)} 秒 · 后台峰值 ${displayBytes(stat.peakRss)}`;
    details.append(measurement);
  }
  if (doc.warning && !["unavailable", "error"].includes(stat.phase)) {
    const message = document.createElement("div");
    message.textContent = doc.warning;
    details.append(message);
  }
  if (selectedBoard?.record.cropped) {
    const clipped = document.createElement("div");
    clipped.textContent = "画板超出合成图的区域以透明显示";
    details.append(clipped);
  }
}

function position(element, x, y) {
  element.style.transform = `translate(${Math.round(x)}px, ${Math.round(y)}px)`;
}

function overlaps(a, b) {
  return a.x < b.x + b.width && b.x < a.x + a.width &&
    a.y < b.y + b.height && b.y < a.y + a.height;
}

function renderOverlay() {
  frame = 0;
  const extent = viewer.viewport.getBounds(true);
  const width = stage.clientWidth;
  const height = stage.clientHeight;
  for (const board of boards) {
    const visible = overlaps(extent, board.bounds);
    const { background, label, status, bounds } = board;
    if (!visible) {
      background.hidden = label.hidden = status.hidden = true;
      continue;
    }
    const rect = viewer.viewport.viewportToViewerElementRectangle(bounds);
    const left = Math.max(-1, rect.x);
    const top = Math.max(-1, rect.y);
    const right = Math.min(width + 1, rect.x + rect.width);
    const bottom = Math.min(height + 1, rect.y + rect.height);
    background.hidden = false;
    position(background, left, top);
    background.style.width = `${Math.max(0, Math.ceil(right - left))}px`;
    background.style.height = `${Math.max(0, Math.ceil(bottom - top))}px`;
    label.hidden = rect.width < 40 || rect.y < 25 || right - left < 38;
    position(label, left, rect.y - 22);
    label.style.maxWidth = `${Math.max(0, right - left)}px`;
    status.hidden = (board.firstTileAt !== null && !board.failed) || right - left < 96 || bottom - top < 38;
    if (!status.hidden) {
      position(status, left + 6, top + 6);
      status.style.maxWidth = `${Math.max(0, right - left - 12)}px`;
      const message = board.failed ? "瓦片读取失败 · 请重新扫描" :
        board.doc.status.phase === "ready" ? "正在加载画板" : phaseLabel(board.doc.status);
      if (status.textContent !== message) status.textContent = message;
    }
  }
  const percent = Math.round(stage.clientWidth * viewer.viewport.getZoom(true) * 100 / UNIT);
  byId("zoom-number").textContent = percent > 0 ? percent + "%" : "<1%";
}

function scheduleFrame() {
  if (!frame) frame = requestAnimationFrame(renderOverlay);
}

function scheduleVisible() {
  if (requestTimer) return;
  requestTimer = setTimeout(() => { requestTimer = null; syncVisible(); }, 100);
}

function mount(board) {
  const { doc, record, bounds } = board;
  if (board.item || board.pending || board.failed) return;
  board.pending = true;
  const current = generation;
  const tileSource = new OpenSeadragon.TileSource({
    width: record.width, height: record.height, tileSize: 256, tileOverlap: 0,
  });
  tileSource.getTileUrl = (level, x, y) => `/tile/${doc.id}/${board.index}/${level}/${x}/${y}`;
  viewer.addTiledImage({
    tileSource, x: bounds.x, y: bounds.y, width: bounds.width, preload: false,
    success: event => {
      if (current !== generation) {
        viewer.world.removeItem(event.item);
        return;
      }
      board.pending = false;
      board.item = event.item;
      board.item.shelfBoard = board;
      scheduleFrame();
    },
    error: () => {
      board.pending = false;
      board.failed = true;
      scheduleFrame();
    },
  });
}

function syncVisible() {
  const visible = viewer.viewport.getBounds(true);
  const center = visible.getCenter();
  const relevant = boards.filter(board => overlaps(visible, board.bounds));
  relevant.sort((a, b) => a.bounds.getCenter().distanceTo(center) - b.bounds.getCenter().distanceTo(center));
  for (const board of relevant) {
    if (board.doc.status.phase === "ready") mount(board);
    else if (board.doc.status.phase === "waiting") requestPreparation(board.doc);
  }
  scheduleFrame();
}

async function requestPreparation(doc) {
  if (doc.status.phase !== "waiting" || requested.has(doc.id)) return;
  requested.add(doc.id);
  try {
    doc.status = await api("/api/prepare", { id: doc.id });
  } catch (error) {
    doc.status = { phase: "error", message: error.message };
  }
  if (doc === selection) renderDetails();
  scheduleFrame();
}

async function pollStatus() {
  if (pollBusy || !documents.some(doc => ["queued", "preparing"].includes(doc.status.phase))) return;
  pollBusy = true;
  try {
    const updates = await api("/api/status");
    let ready = false;
    for (const doc of documents) {
      if (!updates[doc.id]) continue;
      if (updates[doc.id].phase === "ready" && doc.status.phase !== "ready") ready = true;
      doc.status = updates[doc.id];
    }
    if (ready) syncVisible();
    renderDetails();
    scheduleFrame();
  } catch (error) {
    notice(error.message);
  } finally {
    pollBusy = false;
  }
}

async function scan(path) {
  if (scanning || !path) return;
  scanning = true;
  const controls = [byId("scan"), byId("choose"), byId("choose-empty")];
  for (const control of controls) control.disabled = true;
  notice("正在读取文件索引…");
  try {
    const catalog = await api("/api/folder", { folder: path });
    notice("");
    setCatalog(catalog);
  } catch (error) {
    notice(error.message);
  } finally {
    scanning = false;
    for (const control of controls) control.disabled = false;
  }
}

async function browseFolder(path) {
  const request = ++pickerRequest;
  const list = byId("picker-list");
  const errorBox = byId("picker-error");
  const up = byId("picker-up");
  const confirm = byId("picker-confirm");
  errorBox.hidden = true;
  list.setAttribute("aria-busy", "true");
  up.disabled = confirm.disabled = true;
  try {
    const directory = await api("/api/folders", { folder: path || null });
    if (request !== pickerRequest || !picker.open) return;
    pickerDirectory = directory;
    byId("picker-path").textContent = directory.folder;
    const rows = document.createDocumentFragment();
    for (const name of directory.children) {
      const row = document.createElement("button");
      row.className = "picker-folder";
      row.type = "button";
      row.textContent = name;
      row.addEventListener("click", () => browseFolder(directory.folder.replace(/\/$/, "") + "/" + name));
      rows.append(row);
    }
    if (!directory.children.length) {
      const empty = document.createElement("p");
      empty.textContent = "此处没有子文件夹";
      rows.append(empty);
    }
    list.replaceChildren(rows);
    list.scrollTop = 0;
  } catch (error) {
    if (request !== pickerRequest || !picker.open) return;
    errorBox.textContent = error.message;
    errorBox.hidden = false;
  } finally {
    if (request === pickerRequest && picker.open) {
      list.removeAttribute("aria-busy");
      up.disabled = !pickerDirectory?.parent;
      confirm.disabled = !pickerDirectory;
    }
  }
}

function openPicker() {
  if (scanning || picker.open) return;
  const desktop = window.webkit?.messageHandlers?.chooseFolder;
  if (desktop) {
    desktop.postMessage(null);
    return;
  }
  pickerDirectory = null;
  byId("picker-path").textContent = "";
  byId("picker-list").replaceChildren();
  picker.showModal();
  browseFolder(folder);
}

function zoom(factor) {
  if (!totalBounds) return;
  viewer.viewport.zoomBy(factor);
  viewer.viewport.applyConstraints();
  scheduleVisible();
}

viewer.addHandler("update-viewport", scheduleFrame);
viewer.addHandler("animation-finish", scheduleVisible);
viewer.addHandler("canvas-scroll", scheduleVisible);
viewer.addHandler("canvas-drag", scheduleVisible);
viewer.addHandler("canvas-release", scheduleVisible);
viewer.addHandler("resize", () => { scheduleFrame(); scheduleVisible(); });
viewer.addHandler("tile-drawn", event => {
  const board = event.tiledImage?.shelfBoard;
  if (board && board.firstTileAt === null) {
    board.firstTileAt = performance.now();
    scheduleFrame();
  }
  if (board && board.overviewAt === null && event.tile.level >= Math.min(8, event.tiledImage.source.maxLevel)) {
    board.overviewAt = performance.now();
  }
});
viewer.addHandler("tile-load-failed", event => {
  const board = event.tiledImage?.shelfBoard;
  if (board) {
    board.failed = true;
    scheduleFrame();
  }
});
byId("folder-form").addEventListener("submit", event => {
  event.preventDefault();
  scan(byId("folder").value.trim());
});
byId("choose").addEventListener("click", openPicker);
byId("choose-empty").addEventListener("click", openPicker);
byId("picker-cancel").addEventListener("click", () => picker.close());
byId("picker-up").addEventListener("click", () => {
  if (pickerDirectory?.parent) browseFolder(pickerDirectory.parent);
});
byId("picker-confirm").addEventListener("click", () => {
  if (!pickerDirectory) return;
  picker.close();
  scan(pickerDirectory.folder);
});
byId("fit").addEventListener("click", () => showBounds(totalBounds));
byId("zoom-in").addEventListener("click", () => zoom(1.45));
byId("zoom-out").addEventListener("click", () => zoom(1 / 1.45));
byId("zoom-number").addEventListener("click", () => {
  if (!totalBounds) return;
  const center = viewer.viewport.getCenter();
  const target = selectedBoard || selection?.items?.[0] || boards[0];
  if (target && !boards.some(board => board.bounds.containsPoint(center))) {
    viewer.viewport.panTo(target.bounds.getCenter());
  }
  viewer.viewport.zoomTo(UNIT / stage.clientWidth);
  scheduleVisible();
});
setInterval(pollStatus, 250);
api("/api/catalog").then(setCatalog).catch(error => notice(error.message));
