"use strict";

class ComparisonPane {
  constructor(element, { unit, checker, tileSource, wheelZoom, moved }) {
    this.element = element;
    this.host = element.querySelector(".compare-viewer");
    this.canvas = element.querySelector("canvas");
    this.context = this.canvas.getContext("2d");
    this.pattern = this.context.createPattern(checker, "repeat");
    this.unit = unit;
    this.tileSource = tileSource;
    this.wheelZoom = wheelZoom;
    this.moved = moved;
    this.label = element.getAttribute("aria-label");
    this.heading = element.querySelector("h2");
    this.metadata = element.querySelector("p");
    this.quality = element.querySelector(".compare-quality");
    this.output = element.querySelector("output");
    this.center = new OpenSeadragon.Point(0, 0);
    this.scale = 1;
    this.width = this.height = 0;
    this.fitMode = true;
    this.board = null;
    this.media = 0;
    this.host.tabIndex = 0;
    this.viewer = OpenSeadragon({
      element: this.host, showNavigationControl: false, preserveViewport: true,
      mouseNavEnabled: false, autoResize: false, drawer: "canvas", blendTime: 0,
      imageLoaderLimit: 2, maxImageCacheCount: 48, timeout: 15000, maxTilesPerFrame: 2,
    });
    this.viewer.addHandler("tile-drawn", event => {
      if (event.tiledImage !== this.item || this.full) return;
      this.full = true;
      this.renderStatus();
      this.draw();
    });
    this.viewer.addHandler("tile-load-failed", event => {
      if (event.tiledImage === this.item && event.maxReached) this.failTile();
    });
    this.input = new AbortController();
    this.bindInput(this.input.signal);
    this.observer = new ResizeObserver(() => this.resize());
    this.observer.observe(this.host);
    this.resize();
  }

  get canNavigate() {
    return Boolean(this.board && this.width && this.height);
  }

  resize() {
    const width = this.host.clientWidth;
    const height = this.host.clientHeight;
    if (!width || !height || (width === this.width && height === this.height)) return;
    this.width = width;
    this.height = height;
    this.viewer.viewport.resize(new OpenSeadragon.Point(width, height), true);
    if (this.fitMode) this.fit();
    else this.setView(this.scale, this.center);
  }

  fitScale() {
    const { width, height } = this.board.record;
    return 0.9 * Math.min(this.width / width, this.height / height);
  }

  fit() {
    if (this.canNavigate) this.setView(this.fitScale(), new OpenSeadragon.Point(0, 0), true);
    else this.draw();
  }

  setView(scale, center, fitMode = false) {
    if (!this.canNavigate) return;
    this.scale = scale;
    this.center = center;
    this.fitMode = fitMode;
    const { viewport } = this.viewer;
    viewport.zoomTo(scale * this.unit / this.width, null, true);
    viewport.panTo(center, true);
    this.viewer.forceRedraw();
    this.output.value = scale < 0.01 ? "<1%" : Math.round(scale * 100) + "%";
    this.draw();
  }

  zoomBy(factor, x = this.width / 2, y = this.height / 2) {
    if (!this.canNavigate) return;
    const scale = Math.max(Math.min(0.01, this.fitScale() / 3), Math.min(this.scale * factor, 32));
    const offset = new OpenSeadragon.Point(x - this.width / 2, y - this.height / 2);
    const center = this.center.plus(offset.times((1 / this.scale - 1 / scale) / this.unit));
    this.setView(scale, center);
    this.moved(this);
  }

  pan(dx, dy) {
    if (!this.canNavigate || (!dx && !dy)) return;
    const delta = new OpenSeadragon.Point(dx, dy).divide(this.scale * this.unit);
    this.setView(this.scale, this.center.plus(delta));
    this.moved(this);
  }

  bindInput(signal) {
    let drag;
    this.host.addEventListener("pointerdown", event => {
      if (!this.canNavigate || drag || (event.button !== 0 && event.button !== 1)) return;
      this.host.focus({ preventScroll: true });
      this.host.setPointerCapture(event.pointerId);
      drag = { id: event.pointerId, x: event.clientX, y: event.clientY };
      event.preventDefault();
    }, { signal });
    this.host.addEventListener("pointermove", event => {
      if (drag?.id !== event.pointerId) return;
      this.pan(drag.x - event.clientX, drag.y - event.clientY);
      drag.x = event.clientX;
      drag.y = event.clientY;
    }, { signal });
    this.host.addEventListener("lostpointercapture", () => { drag = null; }, { signal });
    this.host.addEventListener("wheel", event => {
      if (!this.canNavigate) return;
      event.preventDefault();
      const unit = event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? this.height : 1;
      if (event.ctrlKey || (event.altKey !== this.wheelZoom())) {
        const bounds = this.host.getBoundingClientRect();
        const power = Math.max(-1.2, Math.min(1.2, -event.deltaY * unit / 260));
        this.zoomBy(Math.exp(power), event.clientX - bounds.left, event.clientY - bounds.top);
      } else {
        const horizontal = event.shiftKey && !event.deltaX;
        this.pan((horizontal ? event.deltaY : event.deltaX) * unit, horizontal ? 0 : event.deltaY * unit);
      }
    }, { passive: false, signal });
    this.host.addEventListener("keydown", event => {
      const directions = { ArrowLeft: [-40, 0], ArrowRight: [40, 0], ArrowUp: [0, -40], ArrowDown: [0, 40] };
      const delta = directions[event.key];
      if (!delta || event.metaKey || event.ctrlKey || event.altKey) return;
      event.preventDefault();
      this.pan(...delta);
    }, { signal });
  }

  setBoard(board) {
    if (this.board !== board) {
      const old = this.board;
      const sameArea = old && board && old.doc.name === board.doc.name &&
        old.name === board.name && old.record.width === board.record.width && old.record.height === board.record.height;
      this.board = board;
      this.clearMedia();
      this.heading.textContent = board?.name || this.label;
      this.heading.title = board?.name || "";
      const metadata = board ? `${board.doc.name} · ${board.record.width} × ${board.record.height} px` : "";
      this.metadata.textContent = metadata;
      this.metadata.title = metadata;
      if (!board) this.output.value = "";
      if (!sameArea || this.fitMode) this.fit();
    }

    if (this.board) this.refreshMedia();
    this.renderStatus();
    this.draw();
  }

  clearMedia() {
    this.media++;
    if (this.item) this.viewer.world.removeItem(this.item);
    this.item = this.fallback = null;
    this.full = this.failed = false;
    this.phase = null;
  }

  refreshMedia() {
    const { doc } = this.board;
    const phase = doc.status.phase;
    const previous = this.phase;
    if (phase === previous) return;
    if (previous === "ready") this.clearMedia();
    this.phase = phase;
    if (doc.sourceUnverified) return;
    if (phase !== "ready") {
      if (!this.fallback && (previous === null || previous === "ready" || phase === "limited")) this.loadFallback();
      return;
    }

    const media = this.media;
    const { width, height } = this.board.record;
    this.viewer.addTiledImage({
      tileSource: this.tileSource(this.board),
      x: -width / (2 * this.unit), y: -height / (2 * this.unit), width: width / this.unit,
      success: event => {
        if (media !== this.media) {
          this.viewer?.world.removeItem(event.item);
          return;
        }
        this.item = event.item;
      },
      error: () => {
        if (media === this.media) this.failTile();
      },
    });
  }

  failTile() {
    if (this.failed) return;
    this.clearMedia();
    this.phase = this.board.doc.status.phase;
    this.failed = true;
    this.loadFallback();
    this.renderStatus();
    this.draw();
  }

  loadFallback() {
    const media = this.media;
    const { doc, index } = this.board;
    const load = (path, documentImage) => {
      const image = new Image();
      image.onload = () => {
        if (media !== this.media) return;
        this.fallback = { image, documentImage };
        this.renderStatus();
        this.draw();
      };
      image.onerror = () => {
        if (media === this.media && !documentImage && doc.thumbnail) load("/thumbnail/" + doc.id, true);
      };
      image.src = path;
    };
    load(`/preview/${doc.id}/${index}`, false);
  }

  renderStatus() {
    const status = this.board?.doc.status;
    let label = "从侧栏选择画板";
    let quality = "";
    if (this.full) label = "全分辨率";
    else if (this.fallback) {
      quality = "fallback";
      label = this.fallback.documentImage ? "低清 · 文档缩略图" : "低清 · 缓存预览";
      if (status.phase === "preparing") label += "，正在解码";
    } else if (this.failed) label = "无法载入瓦片，可刷新重试";
    else if (status?.phase === "ready") label = "正在载入全分辨率";
    else if (status?.phase === "preparing") label = `正在解码 ${Math.floor((status.progress || 0) * 100)}%`;
    else if (status) label = status.message || "正在准备预览";
    if (this.quality.textContent !== label) this.quality.textContent = label;
    this.quality.dataset.quality = quality;
  }

  draw() {
    if (!this.width || !this.height) return;
    const ratio = Math.min(devicePixelRatio || 1, 2);
    const { canvas, context, width, height, board, scale, center } = this;
    const pixelWidth = Math.ceil(width * ratio);
    const pixelHeight = Math.ceil(height * ratio);
    if (canvas.width !== pixelWidth) canvas.width = pixelWidth;
    if (canvas.height !== pixelHeight) canvas.height = pixelHeight;
    context.setTransform(ratio, 0, 0, ratio, 0, 0);
    context.clearRect(0, 0, width, height);
    if (!board) return;
    const w = board.record.width * scale;
    const h = board.record.height * scale;
    const x = (width - w) / 2 - center.x * this.unit * scale;
    const y = (height - h) / 2 - center.y * this.unit * scale;
    context.fillStyle = this.pattern;
    context.fillRect(x, y, w, h);
    if (!this.full && this.fallback) {
      const { image, documentImage } = this.fallback;
      if (documentImage) {
        context.save();
        context.beginPath();
        context.rect(x, y, w, h);
        context.clip();
        context.drawImage(image, x - board.record.x * scale, y - board.record.y * scale,
          board.doc.width * scale, board.doc.height * scale);
        context.restore();
      } else {
        context.drawImage(image, x, y, w, h);
      }
    }
    context.strokeStyle = "#b0a99a";
    context.strokeRect(x, y, w, h);
  }

  destroy() {
    this.media++;
    this.observer.disconnect();
    this.input.abort();
    this.viewer.destroy();
    this.viewer = null;
  }
}

class BoardComparison {
  constructor(element, options) {
    this.element = element;
    this.options = options;
    this.linked = element.querySelector("#link-compare");
    this.panes = [];
  }

  get open() {
    return !this.element.hidden;
  }

  show(boards) {
    if (!this.open) {
      this.element.hidden = false;
      this.panes = Array.from(this.element.querySelectorAll(".compare-pane"), element =>
        new ComparisonPane(element, { ...this.options, moved: source => this.syncFrom(source) }));
    }
    this.update(boards);
  }

  hide() {
    for (const pane of this.panes) pane.destroy();
    this.panes = [];
    this.element.hidden = true;
  }

  update(boards, retry = false) {
    for (const [index, pane] of this.panes.entries()) {
      if (retry && pane.failed) pane.clearMedia();
      pane.setBoard(boards[index]);
    }
  }

  syncFrom(source) {
    if (!this.linked.checked) return;
    for (const pane of this.panes) {
      if (pane !== source) pane.setView(source.scale, source.center);
    }
  }

  fit() {
    for (const pane of this.panes) pane.fit();
  }

  actualSize() {
    for (const pane of this.panes) pane.setView(1, new OpenSeadragon.Point(0, 0));
  }

  zoomBy(factor) {
    const available = this.panes.filter(item => item.canNavigate);
    const pane = available.find(item => item.host === document.activeElement) || (this.linked.checked && available[0]);
    if (pane) pane.zoomBy(factor);
    else for (const item of available) item.zoomBy(factor);
  }

  magnify(factor, x, y) {
    for (const pane of this.panes) {
      const rect = pane.host.getBoundingClientRect();
      if (x < rect.left || x > rect.right || y < rect.top || y > rect.bottom) continue;
      pane.zoomBy(factor, x - rect.left, y - rect.top);
      break;
    }
  }
}
