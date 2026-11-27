"use strict";

const byId = id => document.getElementById(id);
const startup = byId("startup-screen");
const stage = byId("stage");
const viewerElement = byId("viewer");
const backgrounds = byId("board-backgrounds");
const context = backgrounds.getContext("2d");
const documentList = byId("documents");
const details = byId("details");
const folderInput = byId("folder");
const openFolderButton = byId("open-folder");
const historyToggle = byId("folder-history-toggle");
const historyList = byId("folder-history");
const picker = byId("folder-picker");
const scanCat = byId("scan-cat");
const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)");
let showScanCat = false;
const viewer = OpenSeadragon({
  element: viewerElement, showNavigationControl: false, preserveViewport: true, mouseNavEnabled: false,
  drawer: "canvas", animationTime: 0.20, blendTime: 0.06, imageLoaderLimit: 4,
  maxImageCacheCount: 80, timeout: 15000, maxTilesPerFrame: 2, visibilityRatio: 0,
});

const UNIT = 1000;
const ROW_HEIGHT = 40;
const DETAIL_MIN = 36;
const TILE_SOURCES = 48;
const OVERVIEW_BUDGET = 160;
const codecNames = ["RAW", "RLE", "ZIP", "ZIP + 预测"];
const mounted = new Set();
const thumbnailCache = new Map();
const checker = document.createElement("canvas");
checker.width = checker.height = 16;
const check = checker.getContext("2d");
check.fillStyle = "#f7f4e9";
check.fillRect(0, 0, 16, 16);
check.fillStyle = "#e5e1d4";
check.fillRect(0, 0, 8, 8);
check.fillRect(8, 8, 8, 8);
const checkerPattern = context.createPattern(checker, "repeat");

let documents = [];
let docsById = new Map();
const boardPreviews = new Map();
const attemptedZip = new Set();
let previewRequests = 0;
let boards = [];
let rows = [];
let selection = null;
let selectedBoard = null;
let totalBounds = null;
let spatial = null;
let overview = null;
let folder = "";
let generation = 0;
let frame = 0;
let listFrame = 0;
let requestTimer;
let noticeTimer;
let scanning = false;
let historyRequest;
let pollBusy = false;
let pickerDirectory = null;
let pickerRequest = 0;
let interested = [];
let interestKey = "";
let interestRequest = 0;

const listSpacer = document.createElement("div");
const listWindow = document.createElement("div");
listSpacer.className = "list-spacer";
listWindow.className = "list-window";
listSpacer.append(listWindow);
documentList.append(listSpacer);

function displayBytes(size) {
  if (size >= 1024 ** 3) return (size / 1024 ** 3).toFixed(2) + " GiB";
  if (size >= 1024 ** 2) return (size / 1024 ** 2).toFixed(1) + " MiB";
  return Math.max(1, Math.round(size / 1024)) + " KiB";
}

async function api(url, data, signal) {
  const response = await fetch(url, data === undefined ? { signal } : {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(data),
    signal,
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
  for (const item of items) bounds = bounds ? bounds.union(item.bounds) : item.bounds.clone();
  return bounds;
}

function showBounds(rect, instant = false) {
  if (!rect) return;
  const gutter = Math.max(0.02, Math.max(rect.width, rect.height) * 0.05);
  viewer.viewport.fitBounds(new OpenSeadragon.Rect(
    rect.x - gutter, rect.y - gutter, rect.width + 2 * gutter, rect.height + 2 * gutter,
  ), instant || !viewer.isOpen());
  scheduleFrame();
  scheduleVisible();
}

function describe(doc) {
  let left = Infinity;
  let top = Infinity;
  let right = -Infinity;
  let bottom = -Infinity;
  for (const b of doc.boards) {
    left = Math.min(left, b.x); top = Math.min(top, b.y);
    right = Math.max(right, b.x + b.width); bottom = Math.max(bottom, b.y + b.height);
  }
  return { left, top, width: right - left, height: bottom - top };
}

function placeDocument(doc, shape, x, y, slotWidth = shape.width, slotHeight = shape.height) {
  doc.slot = { x, y, width: slotWidth, height: slotHeight };
  doc.items = doc.boards.map((record, index) => ({
    doc, record, index, item: null, pending: false, failed: false, firstTileAt: null, overviewAt: null,
    name: record.name === "整张文档" ? doc.name.split("/").pop() : record.name,
    bounds: new OpenSeadragon.Rect(
      (x + record.x - shape.left) / UNIT, (y + record.y - shape.top) / UNIT,
      record.width / UNIT, record.height / UNIT,
    ),
  }));
}

function arrange(previous) {
  const layouts = documents.filter(doc => doc.boards.length).map(doc => ({ doc, shape: describe(doc) }));
  const widths = layouts.map(layout => layout.shape.width).sort((a, b) => a - b);
  const typical = widths[Math.floor(widths.length / 2)] || 1000;
  const gutter = Math.max(160, Math.min(typical / 6, 2500));
  const wrapWidth = typical * 3;
  const fresh = [];
  let bottom = 0;
  for (const { doc, shape } of layouts) {
    const oldSlot = previous.get(doc.name)?.slot;
    if (doc.slot) {
      bottom = Math.max(bottom, doc.slot.y + doc.slot.height);
    } else if (oldSlot && shape.width <= oldSlot.width && shape.height <= oldSlot.height) {
      placeDocument(doc, shape, oldSlot.x, oldSlot.y, oldSlot.width, oldSlot.height);
      bottom = Math.max(bottom, oldSlot.y + oldSlot.height);
    } else {
      fresh.push({ doc, shape });
    }
  }
  let x = 0;
  let y = bottom ? bottom + gutter : 0;
  let rowHeight = 0;
  for (const { doc, shape } of fresh) {
    if (x && x + shape.width > wrapWidth) {
      x = 0;
      y += rowHeight + gutter;
      rowHeight = 0;
    }
    placeDocument(doc, shape, x, y);
    x += shape.width + gutter;
    rowHeight = Math.max(rowHeight, shape.height);
  }
  boards = [];
  for (const doc of documents) for (const item of doc.items || []) boards.push(item);
}

function unmount(board) {
  if (board.item) viewer.world.removeItem(board.item);
  board.item = null;
  board.firstTileAt = null;
  board.overviewAt = null;
  mounted.delete(board);
}

function setCatalog(catalog) {
  const sameFolder = folder && folder === catalog.folder;
  const hadScene = Boolean(totalBounds);
  const previous = new Map(sameFolder ? documents.map(doc => [doc.name, doc]) : []);
  const previousSelection = sameFolder ? selection : null;
  const previousBoard = sameFolder ? selectedBoard : null;
  const known = new Set(catalog.documents.map(doc => doc.id));
  if (!sameFolder) {
    generation += 1;
    viewer.close();
    mounted.clear();
    thumbnailCache.clear();
    boardPreviews.clear();
    attemptedZip.clear();
    interested = [];
    interestKey = "";
    documentList.scrollTop = 0;
  } else {
    for (const board of mounted) if (!known.has(board.doc.id) || board.failed) unmount(board);
    for (const board of boards) if (board.failed) board.failed = false;
    for (const id of attemptedZip) if (!known.has(id)) attemptedZip.delete(id);
  }
  documents = catalog.documents.map(doc => {
    const old = previous.get(doc.name);
    if (old?.id !== doc.id) return doc;
    old.status = doc.status;
    return old;
  });
  docsById = new Map(documents.map(doc => [doc.id, doc]));
  folder = catalog.folder;
  folderInput.value = folder;
  openFolderButton.disabled = !folder;
  byId("refresh").disabled = !folder;
  const sceneChanged = !sameFolder || previous.size !== documents.length ||
    documents.some(doc => previous.get(doc.name) !== doc);
  if (sceneChanged) {
    arrange(previous);
    spatial = buildSpatial(boards);
    totalBounds = spatial?.bounds || null;
    overview = makeOverview(totalBounds);
  }
  selection = documents.find(doc => doc.name === previousSelection?.name)
    || documents.find(doc => doc.boards.length) || documents[0] || null;
  selectedBoard = previousBoard && selection?.items?.find(
    item => item.index === previousBoard.index && item.name === previousBoard.name,
  ) || null;
  byId("empty").hidden = boards.length !== 0;
  byId("empty").querySelector("h2").textContent = folder ? "这个文件夹没有可排列的画板" : "打开设计文件夹";
  byId("empty").querySelector("p").textContent = folder
    ? "可以查看左侧文件状态，或选取另一个文件夹。" : "把 PSD 和 PSB 的画板放在一张画布上浏览。";
  byId("counts").textContent = folder ? `${documents.length} 个文件 · ${boards.length} 个画板` : "";
  if (sceneChanged) rebuildRows();
  updateSelection();
  if (totalBounds && (!sameFolder || !hadScene)) showBounds(totalBounds, true);
  scheduleFrame();
  syncVisible();
}

function rebuildRows() {
  const query = byId("board-search").value.trim().toLocaleLowerCase();
  rows = [];
  for (const doc of documents) {
    const matched = !query || doc.name.toLocaleLowerCase().includes(query);
    const items = matched ? doc.items || [] : (doc.items || []).filter(item => item.name.toLocaleLowerCase().includes(query));
    if (!matched && !items.length) continue;
    rows.push({ doc, item: null });
    for (const item of items) rows.push({ doc, item });
  }
  listSpacer.style.height = `${Math.max(ROW_HEIGHT, ROW_HEIGHT * rows.length)}px`;
  renderList();
}

function renderList() {
  listFrame = 0;
  const start = Math.min(rows.length, Math.max(0, Math.floor(documentList.scrollTop / ROW_HEIGHT) - 5));
  const end = Math.min(rows.length, start + Math.ceil(documentList.clientHeight / ROW_HEIGHT) + 12);
  listWindow.style.transform = `translateY(${start * ROW_HEIGHT}px)`;
  const content = document.createDocumentFragment();
  if (!rows.length && documents.length) {
    const empty = document.createElement("p");
    empty.className = "list-empty";
    empty.textContent = "没有匹配的画板或文件";
    content.append(empty);
  }
  for (let index = start; index < end; index += 1) {
    const { doc, item } = rows[index];
    const button = document.createElement("button");
    button.className = item ? "shelf-row is-board" : "shelf-row";
    button.type = "button";
    button.dataset.row = String(index);
    button.title = item ? `${item.name} · ${doc.name}` : doc.name;
    button.setAttribute("aria-pressed", String(item ? selectedBoard === item : doc === selection && !selectedBoard));
    const title = document.createElement("span");
    title.textContent = item?.name || doc.name;
    const note = document.createElement("small");
    note.textContent = item ? `${item.record.width} × ${item.record.height}`
      : `${doc.boards.length} 个画板${doc.size ? " · " + displayBytes(doc.size) : ""}`;
    button.append(title, note);
    content.append(button);
  }
  listWindow.replaceChildren(content);
}

function updateSelection() {
  renderDetails();
  byId("open-photoshop").hidden = !selectedBoard || !window.webkit?.messageHandlers?.openInPhotoshop;
  for (const button of listWindow.querySelectorAll("[data-row]")) {
    const { doc, item } = rows[Number(button.dataset.row)];
    button.setAttribute("aria-pressed", String(item ? selectedBoard === item : doc === selection && !selectedBoard));
  }
}

function selectDocument(doc, board = null, navigate = true) {
  selection = doc;
  selectedBoard = board;
  attemptedZip.delete(doc.id);
  updateSelection();
  if (navigate) showBounds(board?.bounds || boundsFor(doc.items || []));
  scheduleFrame();
  scheduleVisible();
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

function overlaps(a, b) {
  return a.x < b.x + b.width && b.x < a.x + a.width &&
    a.y < b.y + b.height && b.y < a.y + a.height;
}

function buildSpatial(items, axis = "y") {
  if (!items.length) return null;
  const bounds = boundsFor(items);
  if (items.length <= 12) return { bounds, items };
  const sorted = [...items].sort((a, b) => a.bounds[axis] - b.bounds[axis]);
  const tail = sorted.length >> 1;
  const nextAxis = axis === "y" ? "x" : "y";
  return { bounds, left: buildSpatial(sorted.slice(0, tail), nextAxis),
    right: buildSpatial(sorted.slice(tail), nextAxis) };
}

function findBoards(rect, limit, keep = () => true) {
  const result = [];
  function visit(node) {
    if (!node || result.length >= limit || !overlaps(node.bounds, rect)) return;
    if (node.items) {
      for (const board of node.items) {
        if (overlaps(board.bounds, rect) && keep(board)) result.push(board);
        if (result.length >= limit) break;
      }
    } else {
      visit(node.left);
      visit(node.right);
    }
  }
  visit(spatial);
  return result;
}

function makeOverview(bounds) {
  if (!bounds) return null;
  const image = document.createElement("canvas");
  const scale = 2048 / Math.max(bounds.width, bounds.height);
  image.width = Math.max(1, Math.ceil(bounds.width * scale));
  image.height = Math.max(1, Math.ceil(bounds.height * scale));
  const ctx = image.getContext("2d");
  ctx.fillStyle = "#c6c9b8";
  for (const { bounds: b } of boards) {
    ctx.fillRect((b.x - bounds.x) * scale, (b.y - bounds.y) * scale,
      Math.max(1, b.width * scale), Math.max(1, b.height * scale));
  }
  return image;
}

function drawOverview(extent, scale) {
  const bounds = totalBounds;
  const x = Math.max(bounds.x, extent.x);
  const y = Math.max(bounds.y, extent.y);
  const right = Math.min(bounds.x + bounds.width, extent.x + extent.width);
  const bottom = Math.min(bounds.y + bounds.height, extent.y + extent.height);
  const w = right - x, h = bottom - y;
  if (w <= 0 || h <= 0) return;
  const sx = overview.width / bounds.width, sy = overview.height / bounds.height;
  context.drawImage(overview, (x - bounds.x) * sx, (y - bounds.y) * sy, w * sx, h * sy,
    (x - extent.x) * scale, (y - extent.y) * scale, w * scale, h * scale);
}

function thumbnail(doc) {
  if (!doc.thumbnail) return null;
  let img = thumbnailCache.get(doc.id);
  if (!img) {
    img = new Image();
    img.onload = scheduleFrame;
    img.src = "/thumbnail/" + doc.id;
  }
  thumbnailCache.delete(doc.id);
  thumbnailCache.set(doc.id, img);
  if (thumbnailCache.size > 12) thumbnailCache.delete(thumbnailCache.keys().next().value);
  return img.complete && img.naturalWidth ? img : null;
}

function previewKey(board) {
  return `${board.doc.id}/${board.index}`;
}

function loadBoardPreview(board) {
  if (previewRequests >= 4 || board.firstTileAt !== null) return;
  const key = previewKey(board);
  const cached = boardPreviews.get(key);
  if (cached && (cached.image || cached.pending || cached.phase === board.doc.status.phase)) return;
  const image = new Image();
  const record = { phase: board.doc.status.phase, image: null, pending: true };
  boardPreviews.delete(key);
  boardPreviews.set(key, record);
  if (boardPreviews.size > 64) {
    for (const [candidate, value] of boardPreviews) {
      if (!value.pending) {
        boardPreviews.delete(candidate);
        break;
      }
    }
  }
  previewRequests += 1;
  const complete = success => {
    previewRequests -= 1;
    record.pending = false;
    if (success) record.image = image;
    scheduleFrame();
    scheduleVisible();
  };
  image.onload = () => complete(true);
  image.onerror = () => complete(false);
  image.src = "/preview/" + key;
}

function drawBoard(board, extent, scale, width, height) {
  const { bounds: b, doc } = board;
  const x = (b.x - extent.x) * scale, y = (b.y - extent.y) * scale;
  const w = b.width * scale, h = b.height * scale;
  const left = Math.max(0, x), top = Math.max(0, y);
  const right = Math.min(width, x + w), bottom = Math.min(height, y + h);
  context.fillStyle = w > 18 && h > 18 ? checkerPattern : "#c6c9b8";
  context.fillRect(left, top, right - left, bottom - top);
  const cached = boardPreviews.get(previewKey(board))?.image;
  if (cached && board.firstTileAt === null) {
    context.drawImage(cached, x, y, w, h);
  } else if (doc.status.phase === "limited" && w > 45 && h > 45) {
    const img = thumbnail(doc);
    if (img) {
      context.save();
      context.beginPath();
      context.rect(left, top, right - left, bottom - top);
      context.clip();
      const unit = scale / UNIT;
      context.drawImage(img, x - board.record.x * unit, y - board.record.y * unit,
        doc.width * unit, doc.height * unit);
      context.restore();
    }
  }
  context.strokeStyle = board === selectedBoard ? "#66774e" : "#b0a99a";
  context.strokeRect(x - 0.5, y - 0.5, w + 1, h + 1);
  if (w >= 48 && y >= 22 && right - left >= 38) {
    const label = board.name;
    const labelWidth = Math.min(right - left, context.measureText(label).width + 10);
    context.fillStyle = "#f9f7ef";
    context.fillRect(left, y - 21, labelWidth, 18);
    context.fillStyle = "#3b3b32";
    context.fillText(label, left + 5, y - 9, Math.max(0, labelWidth - 10));
  }
  const status = doc.status;
  if ((status.phase !== "ready" || board.failed || board.firstTileAt === null) &&
      right - left >= 115 && bottom - top >= 38) {
    const label = board.failed ? "瓦片读取失败 · 可刷新" :
      status.phase === "ready" ? "正在加载画板" : phaseLabel(status);
    const labelWidth = Math.min(right - left - 10, context.measureText(label).width + 12);
    context.fillStyle = "#3c4933";
    context.fillRect(left + 5, top + 5, labelWidth, 18);
    context.fillStyle = "#f9f7ef";
    context.fillText(label, left + 10, top + 17, Math.max(0, labelWidth - 10));
  }
}

function renderOverlay() {
  frame = 0;
  const extent = viewer.viewport.getBounds(true);
  const width = stage.clientWidth;
  const height = stage.clientHeight;
  const dpr = Math.min(window.devicePixelRatio || 1, 2);
  const pixelWidth = Math.ceil(width * dpr), pixelHeight = Math.ceil(height * dpr);
  if (backgrounds.width !== pixelWidth) backgrounds.width = pixelWidth;
  if (backgrounds.height !== pixelHeight) backgrounds.height = pixelHeight;
  context.setTransform(dpr, 0, 0, dpr, 0, 0);
  context.clearRect(0, 0, width, height);
  context.font = "11px -apple-system, sans-serif";
  const scale = width / extent.width;
  const visible = findBoards(extent, OVERVIEW_BUDGET + 1);
  if (visible.length > OVERVIEW_BUDGET && overview) drawOverview(extent, scale);
  else for (const board of visible) drawBoard(board, extent, scale, width, height);
  const percent = Math.round(scale * 100 / UNIT);
  const label = percent > 0 ? percent + "%" : "<1%";
  if (byId("zoom-number").textContent !== label) byId("zoom-number").textContent = label;
}

function scheduleFrame() {
  if (!frame) frame = requestAnimationFrame(renderOverlay);
}

function drawWithTiles() {
  if (frame) cancelAnimationFrame(frame);
  // Use the same current viewport as the tiled layer, in its draw frame.
  renderOverlay();
}

function scheduleVisible() {
  if (!requestTimer) requestTimer = setTimeout(() => {
    requestTimer = null;
    syncVisible();
  }, 85);
}

function mount(board) {
  const { doc, record, bounds } = board;
  if (board.item || board.pending || board.failed) return;
  board.pending = true;
  mounted.add(board);
  const current = generation;
  const tileSource = new OpenSeadragon.TileSource({
    width: record.width, height: record.height, tileSize: 256, tileOverlap: 0,
  });
  tileSource.getTileUrl = (level, x, y) => `/tile/${doc.id}/${board.index}/${level}/${x}/${y}`;
  viewer.addTiledImage({
    tileSource, x: bounds.x, y: bounds.y, width: bounds.width, preload: false,
    success: event => {
      board.pending = false;
      if (current !== generation || !mounted.has(board)) {
        viewer.world.removeItem(event.item);
        scheduleVisible();
        return;
      }
      board.item = event.item;
      board.item.shelfBoard = board;
      scheduleFrame();
    },
    error: () => {
      board.pending = false;
      if (!mounted.has(board)) return;
      mounted.delete(board);
      board.failed = true;
      scheduleFrame();
    },
  });
}

function finishNavigationWithoutTiles() {
  if (viewer.isOpen()) return false;
  const { viewport } = viewer;
  const target = viewport.getBounds(false);
  if (target.equals(viewport.getBounds(true))) return false;
  // OpenSeadragon stops advancing the viewport when its last image is removed.
  viewport.fitBounds(target, true);
  return true;
}

function syncVisible() {
  finishNavigationWithoutTiles();
  const extent = viewer.viewport.getBounds(true);
  const scale = stage.clientWidth / extent.width;
  const center = extent.getCenter();
  const candidates = findBoards(extent, OVERVIEW_BUDGET,
    board => Math.max(board.bounds.width, board.bounds.height) * scale >= DETAIL_MIN);
  candidates.sort((a, b) => a.bounds.getCenter().distanceTo(center) - b.bounds.getCenter().distanceTo(center));
  const visible = candidates.slice(0, TILE_SOURCES);
  const active = new Set(visible.filter(board => board.doc.status.phase === "ready"));
  for (const board of mounted) if (!active.has(board)) unmount(board);
  if (finishNavigationWithoutTiles()) {
    scheduleFrame();
    scheduleVisible();
    return;
  }
  for (const board of active) mount(board);
  for (const board of visible.slice(0, 10)) {
    if (!active.has(board)) loadBoardPreview(board);
  }

  const candidatesByDocument = new Map();
  const selected = selectedBoard && overlaps(extent, selectedBoard.bounds) ? selectedBoard : null;
  for (const board of [...(selected ? [selected] : []), ...visible]) {
    const { doc } = board;
    if (doc.compression >= 2 && !candidatesByDocument.has(doc.id)) candidatesByDocument.set(doc.id, board);
    if (candidatesByDocument.size === 8) break;
  }
  const ids = [...candidatesByDocument.keys()];
  let target = null;
  for (const [id, board] of candidatesByDocument) {
    const phase = board.doc.status.phase;
    if (phase === "queued" || phase === "preparing") {
      target = id;
      break;
    }
    if (phase !== "waiting" || attemptedZip.has(id)) continue;
    const fallback = boardPreviews.get(previewKey(board));
    const detail = Math.max(board.bounds.width, board.bounds.height) * scale >= 400;
    if (board !== selected && (fallback?.pending || (fallback?.image && !detail))) continue;
    target = id;
    break;
  }
  if (interestSignature(ids, target) !== interestKey) sendInterest(ids, target);
  scheduleFrame();
}

function applyStatuses(updates) {
  let changed = false;
  let redraw = false;
  let selected = false;
  for (const [id, status] of Object.entries(updates)) {
    const doc = docsById.get(id);
    if (!doc) continue;
    if (doc.status.phase !== status.phase) {
      changed = true;
      if (status.phase === "ready") {
        attemptedZip.add(id);
        for (const board of doc.items || []) board.failed = false;
      }
    }
    if (doc.status.phase !== status.phase || doc.status.progress !== status.progress || doc.status.message !== status.message) {
      redraw = true;
      if (doc === selection) selected = true;
    }
    doc.status = status;
  }
  if (changed) scheduleVisible();
  if (selected) renderDetails();
  if (redraw) scheduleFrame();
}

function interestSignature(ids, target) {
  return ids.join(",") + "|" + (target || "");
}

async function sendInterest(ids, target) {
  interestKey = interestSignature(ids, target);
  interested = ids;
  const sequence = ++interestRequest;
  try {
    const statuses = await api("/api/interest", { ids, target });
    if (sequence !== interestRequest) return;
    applyStatuses(statuses);
  } catch (error) {
    if (sequence === interestRequest) {
      interestKey = "";
      notice(error.message);
    }
  }
}

async function pollStatus() {
  if (pollBusy || !interested.length) return;
  const sequence = interestRequest;
  pollBusy = true;
  try {
    const params = new URLSearchParams(interested.map(id => ["id", id]));
    const statuses = await api("/api/status?" + params);
    if (sequence === interestRequest) applyStatuses(statuses);
  } catch (error) {
    notice(error.message);
  } finally {
    pollBusy = false;
  }
}

function syncScanCat() {
  if (!showScanCat || reduceMotion.matches) {
    if (scanCat.hasAttribute("src")) {
      scanCat.pause();
      scanCat.removeAttribute("src");
      scanCat.load();
    }
    return;
  }
  if (!scanCat.hasAttribute("src")) {
    scanCat.src = "/assets/maomao-wait.mp4";
    scanCat.play().catch(() => { /* The poster stays visible if playback is unavailable. */ });
  }
}

reduceMotion.addEventListener("change", syncScanCat);

function renderScan(job) {
  const panel = byId("scan-progress");
  panel.hidden = !job;
  const cold = Boolean(job) && !boards.length;
  stage.classList.toggle("is-cold-scan", cold);
  if (cold !== showScanCat) {
    showScanCat = cold;
    if (cold) scanCat.poster = "/assets/maomao-wait.png";
    syncScanCat();
  }
  if (!job) return;
  const titles = { discovering: "正在扫描文件夹", indexing: "正在检查画板索引", saving: "正在保存索引" };
  byId("scan-title").textContent = titles[job.phase] || "正在载入画板";
  const count = job.phase === "discovering" ? (job.total ? `已发现 ${job.total} 个文件` : "正在查找 PSD 和 PSB")
    : job.total ? `${job.done} / ${job.total} 个文件` : "没有设计文件";
  if (byId("scan-count").textContent !== count) byId("scan-count").textContent = count;
  const meter = byId("scan-meter");
  if (job.phase === "discovering" || !job.total) {
    meter.removeAttribute("value");
  } else {
    meter.max = job.total;
    meter.value = job.done;
  }
}

async function scan(path, { background = false } = {}) {
  if (scanning || !path) return;
  scanning = true;
  closeFolderHistory();
  const controls = [historyToggle, byId("choose"), byId("choose-empty"), byId("refresh")];
  for (const control of controls) control.disabled = true;
  renderScan({ phase: "discovering", total: 0 });
  try {
    let job = await api("/api/scan", { folder: path });
    while (job.phase !== "done" && job.phase !== "error") {
      renderScan(job);
      await new Promise(resolve => setTimeout(resolve, 300));
      job = await api("/api/scan?id=" + encodeURIComponent(job.id));
    }
    if (job.phase === "error") throw new Error(job.message);
    const catalog = await api("/api/catalog");
    setCatalog(catalog);
    if (!background) {
      const { added, modified, removed, warnings } = catalog.changes;
      notice(`新增 ${added} · 更新 ${modified} · 移除 ${removed}${warnings ? ` · ${warnings} 处未能读取` : ""}`);
    }
  } catch (error) {
    notice(error.message);
  } finally {
    scanning = false;
    renderScan(null);
    for (const control of controls) control.disabled = false;
    byId("refresh").disabled = !folder;
  }
}

function closeFolderHistory() {
  historyRequest?.abort();
  historyRequest = null;
  historyList.hidden = true;
  historyToggle.setAttribute("aria-expanded", "false");
}

async function showFolderHistory() {
  const request = new AbortController();
  historyRequest = request;
  const status = document.createElement("p");
  status.setAttribute("role", "status");
  status.textContent = "正在读取历史路径…";
  historyList.replaceChildren(status);
  historyList.hidden = false;
  historyToggle.setAttribute("aria-expanded", "true");
  try {
    const paths = await api("/api/folder-history", undefined, request.signal);
    if (request.signal.aborted) return;
    if (!paths.length) {
      status.textContent = "暂无可用的历史路径";
      return;
    }
    const buttons = paths.map(path => {
      const button = document.createElement("button");
      button.type = "button";
      button.textContent = path;
      if (path === folder) button.setAttribute("aria-current", "true");
      button.addEventListener("click", () => {
        folderInput.focus();
        scan(path);
      });
      return button;
    });
    historyList.replaceChildren(...buttons);
  } catch (error) {
    if (!request.signal.aborted) status.textContent = error.message;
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


let tool = "hand";
let space = false;
let option = false;
let pointer = null;
let gestureScale = 1;
const presets = [0.0625, 0.125, 0.25, 0.5, 1, 2, 3.125, 6.25, 12.5, 16.67, 25, 33.33,
  50, 66.67, 100, 200, 300, 400, 600, 800, 1200, 1600, 3200];

function setTool(value) {
  tool = value;
  for (const name of ["select", "hand", "zoom"]) {
    byId(name + "-tool").setAttribute("aria-pressed", String(tool === name));
  }
  updateCursor();
}

function updateCursor() {
  viewerElement.classList.toggle("is-hand", space || tool === "hand");
  viewerElement.classList.toggle("is-dragging", pointer?.mode === "hand" && pointer.moved);
  viewerElement.classList.toggle("is-zoom", !space && tool === "zoom" && !option);
  viewerElement.classList.toggle("is-zoom-out", !space && tool === "zoom" && option);
}

function worldPoint(clientX, clientY) {
  const rect = viewerElement.getBoundingClientRect();
  return viewer.viewport.pointFromPixel(new OpenSeadragon.Point(clientX - rect.left, clientY - rect.top), true);
}

function setZoom(value, anchor, instant = false) {
  if (!totalBounds) return;
  const width = stage.clientWidth || 1;
  const scale = width / UNIT;
  const fit = Math.min(1 / totalBounds.width, (stage.clientHeight / width) / totalBounds.height);
  viewer.viewport.zoomTo(Math.max(fit / 3, Math.min(value, 32 / scale)), anchor, instant || !viewer.isOpen());
  scheduleFrame();
  scheduleVisible();
}

function zoomBy(factor, anchor, instant = false) {
  setZoom(viewer.viewport.getZoom(instant) * factor, anchor, instant);
}

function zoomStep(direction, anchor = null) {
  const zoomUnit = (stage.clientWidth || 1) * 100 / UNIT;
  const percent = viewer.viewport.getZoom() * zoomUnit;
  const next = direction > 0 ? presets.find(value => value > percent + 0.001)
    : presets.findLast(value => value < percent - 0.001);
  if (next !== undefined) setZoom(next / zoomUnit, anchor || undefined);
  else if (direction < 0) zoomBy(0.5, anchor || undefined);
}

function actualSize() {
  if (!totalBounds) return;
  if (selectedBoard && !selectedBoard.bounds.containsPoint(viewer.viewport.getCenter(true))) {
    viewer.viewport.panTo(selectedBoard.bounds.getCenter(), !viewer.isOpen());
  }
  setZoom(UNIT / (stage.clientWidth || 1));
}

function panPixels(x, y) {
  if (!totalBounds || (!x && !y)) return;
  const vector = viewer.viewport.deltaPointsFromPixels(new OpenSeadragon.Point(x, y), true);
  viewer.viewport.panTo(viewer.viewport.getCenter(true).plus(vector), true);
  scheduleVisible();
}

function selectAt(point) {
  const rect = new OpenSeadragon.Rect(point.x - 0.00001, point.y - 0.00001, 0.00002, 0.00002);
  const candidates = findBoards(rect, 30, board => board.bounds.containsPoint(point));
  const board = candidates.at(-1);
  if (board) {
    selectDocument(board.doc, board, false);
    const row = rows.findIndex(item => item.item === board);
    if (row >= 0 && (row * ROW_HEIGHT < documentList.scrollTop ||
        (row + 1) * ROW_HEIGHT > documentList.scrollTop + documentList.clientHeight)) {
      documentList.scrollTop = Math.max(0, row * ROW_HEIGHT - ROW_HEIGHT);
    }
  }
}

viewerElement.addEventListener("pointerdown", event => {
  if (pointer || !totalBounds || (event.button !== 0 && event.button !== 1)) return;
  const mode = space || event.button === 1 ? "hand" : tool;
  pointer = {
    id: event.pointerId, x: event.clientX, y: event.clientY,
    anchor: worldPoint(event.clientX, event.clientY), startX: event.clientX, startY: event.clientY,
    mode, moved: false,
  };
  viewerElement.setPointerCapture(event.pointerId);
  updateCursor();
  event.preventDefault();
});
viewerElement.addEventListener("pointermove", event => {
  if (!pointer || pointer.id !== event.pointerId) return;
  const dx = event.clientX - pointer.x;
  const dy = event.clientY - pointer.y;
  if (!pointer.moved && Math.hypot(event.clientX - pointer.startX, event.clientY - pointer.startY) < 3) return;
  pointer.x = event.clientX;
  pointer.y = event.clientY;
  pointer.moved = true;
  updateCursor();
  if (pointer.mode === "hand") panPixels(-dx, -dy);
  if (pointer.mode === "zoom") zoomBy(Math.exp(dx / 180), pointer.anchor, true);
});

function endPointer(event, cancelled = false) {
  if (!pointer || pointer.id !== event.pointerId) return;
  const { anchor, mode, moved } = pointer;
  pointer = null;
  updateCursor();
  if (!cancelled && !moved) {
    if (mode === "zoom") zoomStep(event.altKey ? -1 : 1, anchor);
    else if (!space) selectAt(anchor);
  }
  scheduleVisible();
}

viewerElement.addEventListener("pointerup", endPointer);
viewerElement.addEventListener("pointercancel", event => endPointer(event, true));
viewerElement.addEventListener("lostpointercapture", event => endPointer(event, true));
viewerElement.addEventListener("wheel", event => {
  if (!totalBounds) return;
  const unit = event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? stage.clientHeight : 1;
  const wheelZoom = byId("wheel-zoom").checked;
  const zooming = event.ctrlKey || (event.altKey !== wheelZoom);
  event.preventDefault();
  if (zooming) {
    const power = Math.max(-1.2, Math.min(1.2, -event.deltaY * unit / 260));
    zoomBy(Math.exp(power), worldPoint(event.clientX, event.clientY), true);
  } else {
    const dx = event.shiftKey && !event.deltaX ? event.deltaY : event.deltaX;
    const dy = event.shiftKey && !event.deltaX ? 0 : event.deltaY;
    panPixels(dx * unit, dy * unit);
  }
}, { passive: false });

viewerElement.addEventListener("gesturestart", event => {
  gestureScale = 1;
  event.preventDefault();
}, { passive: false });
viewerElement.addEventListener("gesturechange", event => {
  if (!totalBounds || !event.scale) return;
  event.preventDefault();
  zoomBy(event.scale / gestureScale, worldPoint(event.clientX, event.clientY), true);
  gestureScale = event.scale;
}, { passive: false });

function nativeMagnify(factor, x, y) {
  if (startup.isConnected) return;
  const rect = viewerElement.getBoundingClientRect();
  if (x >= rect.left && x <= rect.right && y >= rect.top && y <= rect.bottom) {
    zoomBy(factor, worldPoint(x, y), true);
  }
}

function resetModifiers() {
  space = option = false;
  pointer = null;
  updateCursor();
}

document.addEventListener("keydown", event => {
  if (startup.isConnected) return;
  option = event.altKey;
  updateCursor();
  if (picker.open || event.target.closest?.("input, textarea, [contenteditable]")) return;
  const key = event.key.toLowerCase();
  const command = event.metaKey || event.ctrlKey;
  if (!command && !event.altKey && key === " " && !event.target.closest?.(".shelf-row, .folder-form button")) {
    event.preventDefault();
    space = true;
    updateCursor();
    return;
  }
  if (!command && !event.altKey && ["v", "h", "z"].includes(key)) {
    event.preventDefault();
    setTool({v: "select", h: "hand", z: "zoom"}[key]);
    return;
  }
  if (!command || event.altKey) return;
  if (key === "+" || key === "=") { event.preventDefault(); zoomStep(1); }
  else if (key === "-") { event.preventDefault(); zoomStep(-1); }
  else if (key === "0") { event.preventDefault(); showBounds(selectedBoard?.bounds || totalBounds); }
  else if (key === "1") { event.preventDefault(); actualSize(); }
  else if (key === "r" && folder) { event.preventDefault(); scan(folder); }
});
document.addEventListener("keyup", event => {
  if (event.key === " ") space = false;
  option = event.altKey;
  updateCursor();
});
window.addEventListener("blur", resetModifiers);

viewer.addHandler("update-viewport", drawWithTiles);
viewer.addHandler("animation", scheduleVisible);
viewer.addHandler("animation-finish", scheduleVisible);
viewer.addHandler("resize", () => { scheduleFrame(); scheduleVisible(); renderList(); });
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
  if (board && mounted.has(board) && event.maxReached) {
    board.failed = true;
    scheduleFrame();
  }
});

listWindow.addEventListener("click", event => {
  const node = event.target.closest("[data-row]");
  if (!node) return;
  const { doc, item } = rows[Number(node.dataset.row)];
  selectDocument(doc, item);
});
documentList.addEventListener("scroll", () => {
  if (!listFrame) listFrame = requestAnimationFrame(renderList);
}, { passive: true });
byId("board-search").addEventListener("input", () => {
  documentList.scrollTop = 0;
  rebuildRows();
});
byId("open-photoshop").addEventListener("click", async () => {
  const board = selectedBoard;
  if (!board) return;
  try {
    const source = await api("/api/source", { id: board.doc.id });
    window.webkit?.messageHandlers?.openInPhotoshop?.postMessage(source.path);
  } catch (error) {
    notice(error.message);
  }
});

const folderField = byId("folder-field");
const enteredFolder = () => folderInput.value === folder ? folder : folderInput.value.trim();
folderInput.addEventListener("input", () => { openFolderButton.disabled = !enteredFolder(); });
historyToggle.addEventListener("click", () => {
  if (historyList.hidden) showFolderHistory();
  else closeFolderHistory();
});
for (const eventName of ["pointerdown", "focusin"]) {
  document.addEventListener(eventName, event => {
    if (!historyList.hidden && !folderField.contains(event.target)) closeFolderHistory();
  });
}
folderField.addEventListener("keydown", event => {
  if (event.key !== "Escape" || historyList.hidden) return;
  event.preventDefault();
  historyToggle.focus();
  closeFolderHistory();
});
openFolderButton.addEventListener("click", async () => {
  const path = enteredFolder();
  if (!path) return;
  try {
    await api("/api/open-folder", { folder: path });
  } catch (error) {
    notice(error.message);
  }
});
byId("folder-form").addEventListener("submit", event => {
  event.preventDefault();
  scan(enteredFolder());
});
byId("choose").addEventListener("click", openPicker);
byId("choose-empty").addEventListener("click", openPicker);
byId("refresh").addEventListener("click", () => scan(folder));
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
byId("zoom-in").addEventListener("click", () => zoomStep(1));
byId("zoom-out").addEventListener("click", () => zoomStep(-1));
byId("zoom-number").addEventListener("click", actualSize);
for (const name of ["select", "hand", "zoom"]) byId(name + "-tool").addEventListener("click", () => setTool(name));
byId("wheel-zoom").addEventListener("change", event => {
  api("/api/preferences", { wheelZoom: event.target.checked }).catch(error => notice(error.message));
});
setTool("hand");
setInterval(pollStatus, 350);
const startupRequest = new AbortController();
const startupTimeout = setTimeout(() => startupRequest.abort(), 15000);
startup.dataset.started = "true";
api("/api/catalog", undefined, startupRequest.signal).then(catalog => {
  byId("wheel-zoom").checked = Boolean(catalog.wheelZoom);
  setCatalog(catalog);
  if (catalog.restored && catalog.folder) scan(catalog.folder, { background: true });
}).catch(error => notice(startupRequest.signal.aborted ? "读取素材库超时。" : error.message)).finally(() => {
  clearTimeout(startupTimeout);
  startup.remove();
  document.querySelector(".toolbar").inert = false;
  document.querySelector(".workspace").inert = false;
  window.webkit?.messageHandlers?.shelfStartup?.postMessage("ready");
});
