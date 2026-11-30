"use strict";

const EXPORT_BATCH_LIMIT = 24;
const EXPORT_LABELS = {
  png: "导出 PNG",
  zip: "导出 ZIP",
  grid: "导出 ZIP",
  manifest: "导出清单",
};

function boardKey(board) {
  return [board.doc.id, board.index];
}

function displayStatus(id, text) {
  const node = byId(id);
  node.textContent = text;
  node.hidden = !text;
}

function libraryRow(name, detail) {
  const row = document.createElement("li");
  const metadata = document.createElement("div");
  const title = document.createElement("strong");
  title.textContent = name;
  metadata.append(title);
  if (detail) {
    const sub = document.createElement("small");
    sub.textContent = detail;
    metadata.append(sub);
  }
  row.append(metadata);
  return row;
}

function libraryButton(text, action, accessibleName = text) {
  const button = document.createElement("button");
  button.type = "button";
  button.className = "subtle";
  button.textContent = text;
  button.setAttribute("aria-label", accessibleName);
  button.addEventListener("click", action);
  return button;
}

class BoardLibrary {
  constructor({ currentBoard, lookup, locate, redraw, leaveComparison }) {
    this.currentBoard = currentBoard;
    this.lookup = lookup;
    this.locate = locate;
    this.redraw = redraw;
    this.leaveComparison = leaveComparison;
    this.project = "";
    this.groups = [];
    this.active = 0;
    this.request = 0;
    this.picked = new Map();
    this.exportScope = "current";
    this.exportKind = "png";
    this.sets = byId("collections");
    this.export = byId("export-panel");
    this.bind();
  }

  bind() {
    for (const panel of [this.sets, this.export]) {
      panel.querySelector("[data-close]").addEventListener("click", () => this.closePanel());
    }
    byId("open-collections").addEventListener("click", () => this.openSets("open-collections"));
    byId("add-to-collection").addEventListener("click", () => this.openSets("add-to-collection"));
    byId("toggle-favorite").addEventListener("click", () => {
      const board = this.currentBoard();
      if (!board || board.doc.sourceUnverified) return;
      const saved = this.savedItem(this.groups[0], board);
      this.mutate(saved ? { action: "remove", item: saved.id } : { action: "add", board: boardKey(board) }, 0,
        saved ? "已取消收藏" : "已收藏画板", true);
    });
    byId("collection-select").addEventListener("change", event => {
      this.active = Number(event.target.value);
      this.resetSetForm();
      this.renderSets();
    });
    byId("collection-new").addEventListener("click", () => this.editSet("create"));
    byId("collection-create-add").addEventListener("click", () => this.editSet("create"));
    byId("collection-rename").addEventListener("click", () => this.editSet("rename"));
    byId("collection-cancel-edit").addEventListener("click", () => {
      this.resetSetForm();
      this.renderSets();
      byId(this.collectionTarget ? "collection-create-add" : "collection-new").focus();
    });
    byId("collection-form").addEventListener("submit", event => {
      event.preventDefault();
      this.saveSet();
    });
    byId("collection-delete").addEventListener("click", async () => {
      if (!this.confirmDelete) {
        this.confirmDelete = true;
        this.renderSets();
        displayStatus("collection-status", "再点一次确认删除集合。集合中的源文件会保留。");
        return;
      }
      this.confirmDelete = false;
      await this.mutate({ action: "delete" }, this.active, "已删除集合");
    });
    byId("open-export").addEventListener("click", () => {
      if (this.panelTrigger === "open-export") return this.closePanel();
      this.showPanel(this.export, "open-export");
    });
    byId("export-scope").addEventListener("change", event => {
      const scope = event.target.value;
      if (scope === "batch" && !this.batchStarted) {
        this.batchStarted = true;
        const board = this.currentBoard();
        if (board && !board.doc.sourceUnverified) this.picked.set(boardKey(board).join("/"), board);
      }
      this.exportScope = scope;
      this.exportKind = scope === "batch" ? "zip" : "png";
      this.renderActions();
      this.redraw();
    });
    byId("export-formats").addEventListener("change", event => {
      this.exportKind = event.target.value;
      this.renderExport();
    });
    byId("export-clear").addEventListener("click", () => {
      this.picked.clear();
      this.renderActions();
      this.redraw();
      byId("export-scope").querySelector(":checked").focus();
    });
    byId("export-submit").addEventListener("click", () => this.buildExport(this.exportKind));
    byId("export-copy").addEventListener("click", () => this.buildExport("copy"));
  }

  showPanel(panel, trigger) {
    this.leaveComparison();
    const wasBatch = this.batchPicking;
    this.sets.hidden = panel !== this.sets;
    this.export.hidden = panel !== this.export;
    this.panelTrigger = trigger;
    byId("preview-layout").classList.add("has-panel");
    this.renderActions();
    if (wasBatch !== this.batchPicking) this.redraw();
    panel.querySelector("[data-close]").focus({ preventScroll: true });
  }

  closePanel(restoreFocus = true) {
    const wasBatch = this.batchPicking;
    const trigger = this.panelTrigger;
    if (!trigger) return;
    this.panelTrigger = null;
    this.sets.hidden = this.export.hidden = true;
    byId("preview-layout").classList.remove("has-panel");
    this.renderActions();
    if (wasBatch) this.redraw();
    if (restoreFocus) {
      const control = byId(trigger);
      (control.disabled || control.closest("[hidden]") ? byId("board-search") : control).focus();
    }
  }

  selectProject(project, refresh = false) {
    if (project !== this.project) {
      ++this.request;
      this.closePanel(false);
      this.project = project;
      this.active = 0;
      this.groups = [];
      this.picked.clear();
      this.batchStarted = false;
      this.invalidBatch = false;
      this.exportScope = "current";
      this.exportKind = "png";
      this.exportSignature = null;
      this.resetExportResult();
      refresh = true;
    }
    for (const [key, board] of this.picked) {
      if (!this.lookup(...boardKey(board))) {
        this.picked.delete(key);
        this.invalidBatch = true;
      }
    }
    if (this.collectionTarget && !this.sets.hidden) this.renderSets();
    if (project && refresh && !this.saving) this.refresh();
  }

  async refresh() {
    const request = ++this.request;
    try {
      const groups = await api("/api/collections?" + new URLSearchParams({ project: this.project }));
      if (request === this.request) this.setGroups(groups);
    } catch (error) {
      if (request === this.request && !this.sets.hidden) displayStatus("collection-status", error.message);
    }
  }

  setGroups(groups) {
    this.groups = groups;
    if (!this.group) this.active = 0;
    if (!this.sets.hidden) this.renderSets();
    this.renderActions();
  }

  get group() {
    return this.groups.find(group => group.id === this.active);
  }

  savedItem(group, board) {
    return group?.items.find(saved => saved.match?.id === board.doc.id && saved.match.index === board.index);
  }

  async mutate(data, collection, message, toast = false) {
    if (this.saving) return false;
    this.saving = true;
    const project = this.project;
    ++this.request;
    this.renderActions();
    if (!this.sets.hidden) this.renderSets();
    displayStatus("collection-status", "");
    try {
      const result = await api("/api/collections", { project, collection, ...data });
      if (project !== this.project) return false;
      if (data.action === "create" || data.action === "delete") this.active = result.selected;
      this.setGroups(result.groups);
      if (message) {
        if (!this.sets.hidden && !toast) displayStatus("collection-status", message);
        else notice(message);
      }
      return true;
    } catch (error) {
      if (project === this.project) {
        if (!this.sets.hidden && !toast) displayStatus("collection-status", error.message);
        else notice(error.message);
      }
      return false;
    } finally {
      this.saving = false;
      this.renderActions();
      if (!this.sets.hidden) this.renderSets();
      if (project !== this.project && this.project) this.refresh();
    }
  }

  renderActions() {
    const board = this.currentBoard();
    const available = Boolean(board && !board.doc.sourceUnverified);
    const saved = available && Boolean(this.savedItem(this.groups[0], board));
    const button = byId("toggle-favorite");
    button.disabled = !available || this.saving || !this.groups.length;
    button.setAttribute("aria-pressed", String(saved));
    byId("favorite-mark").textContent = saved ? "★" : "☆";
    byId("open-collections").disabled = !this.project;
    byId("add-to-collection").disabled = !available;
    byId("open-export").disabled = !this.project;
    for (const id of ["open-collections", "add-to-collection", "open-export"]) {
      byId(id).setAttribute("aria-expanded", String(this.panelTrigger === id));
    }
    const badge = byId("batch-indicator");
    badge.hidden = !this.batchPicking;
    badge.textContent = `已选 ${this.picked.size} 张`;
    if (!this.export.hidden) this.renderExport();
    if (!this.sets.hidden && !this.collectionTarget && board !== this.setBoard) this.renderSets();
  }

  openSets(trigger) {
    if (!this.project) return;
    if (trigger === this.panelTrigger) return this.closePanel();
    this.collectionTarget = trigger === "add-to-collection" ? this.currentBoard() : null;
    this.resetSetForm();
    this.showPanel(this.sets, trigger);
    this.renderSets();
    if (!this.saving) this.refresh();
  }

  editSet(action) {
    this.confirmDelete = false;
    this.editAction = action;
    const input = byId("collection-name");
    input.value = action === "rename" ? this.group.name : "";
    this.renderSets();
    input.focus();
    input.select();
  }

  resetSetForm() {
    this.confirmDelete = false;
    this.editAction = null;
    byId("collection-form").hidden = true;
    displayStatus("collection-status", "");
  }

  async saveSet() {
    const target = this.collectionTarget;
    const project = this.project;
    const name = byId("collection-name").value;
    if (!await this.mutate({ action: this.editAction, name }, this.active, target ? "" : "已保存集合")) return;
    this.editAction = null;
    if (target) {
      if (this.lookup(...boardKey(target))) {
        await this.mutate({ action: "add", board: boardKey(target) }, this.active, `已加入「${this.group.name}」`);
      } else {
        displayStatus("collection-status", "集合已创建。画板已更新，请重新选取。");
      }
    }
    if (!this.sets.hidden && project === this.project) {
      this.renderSets();
      byId(target ? "collection-create-add" : "collection-new").focus({ preventScroll: true });
    }
  }

  renderSets() {
    const target = this.collectionTarget;
    const group = this.group;
    const board = this.setBoard = this.currentBoard();
    const busy = Boolean(this.saving);
    const editing = Boolean(this.editAction);
    byId("collections-title").textContent = target ? "加入集合" : "收藏与集合";
    byId("collection-manager").hidden = Boolean(target);
    byId("collection-destination").hidden = !target;
    byId("collection-form").hidden = !editing;
    byId("collection-name").disabled = busy;
    byId("collection-save").disabled = busy;
    byId("collection-cancel-edit").disabled = busy;
    byId("collection-save").textContent = target ? "创建并加入" : "保存";
    if (target) {
      const usable = this.lookup(...boardKey(target));
      byId("collection-active").textContent = usable ? `${target.name} · ${target.doc.name}` : "画板已更新，请从工具栏重新选择。";
      byId("collection-create-add").disabled = busy || editing || !usable || !this.groups.length;
      const choices = this.groups.filter(item => item.id);
      const list = byId("collection-choices");
      list.replaceChildren(...choices.map(item => {
        const row = libraryRow(item.name, `${item.items.length} 张画板`);
        const added = Boolean(this.savedItem(item, target));
        const button = libraryButton(added ? "已加入" : "加入", async () => {
          if (await this.mutate({ action: "add", board: boardKey(target) }, item.id, `已加入「${item.name}」`)) {
            this.sets.querySelector("[data-close]").focus({ preventScroll: true });
          }
        }, added ? `已加入 ${item.name}` : `加入 ${item.name}`);
        button.disabled = busy || editing || !usable || added;
        row.append(button);
        return row;
      }));
      if (!choices.length) list.append(libraryRow(this.groups.length ? "还没有自定义集合" : "正在读取集合", ""));
      return;
    }
    const select = byId("collection-select");
    select.replaceChildren(...(this.groups.length ? this.groups.map(item => new Option(`${item.name}（${item.items.length}）`, item.id))
      : [new Option("正在读取集合", 0)]));
    select.value = this.active;
    select.disabled = busy;
    byId("collection-new").disabled = busy || editing || !this.groups.length;
    byId("collection-management").hidden = !group?.id;
    byId("collection-rename").disabled = busy || editing;
    byId("collection-delete").disabled = busy || editing;
    byId("collection-delete").textContent = this.confirmDelete ? "确认删除集合" : "删除集合";
    const list = byId("collection-items");
    if (!group?.items.length) {
      list.replaceChildren(libraryRow(group ? "这个集合还没有画板" : "正在读取集合", ""));
      return;
    }
    list.replaceChildren(...group.items.map(saved => {
      const { reference, match, issue } = saved;
      const size = `${reference.rect[2]} × ${reference.rect[3]} px`;
      const row = libraryRow(match?.name || reference.label, `${reference.path} · ${issue || size}`);
      if (match) {
        row.append(libraryButton("定位", () => {
          const found = this.lookup(match.id, match.index);
          if (!found) {
            displayStatus("collection-status", "画板已更新，请重新选择。");
            this.refresh();
            return;
          }
          this.closePanel();
          this.locate(found);
        }, `定位 ${match.name} · ${reference.path}`));
      } else if (board && !board.doc.sourceUnverified && !busy) {
        row.append(libraryButton("关联到当前画板", () => {
          this.mutate({ action: "relink", item: saved.id, board: boardKey(board) }, group.id, "已重新关联画板");
        }, `重新关联 ${reference.label} · ${reference.path}`));
      }
      const remove = libraryButton("移除", () => this.mutate({ action: "remove", item: saved.id }, group.id, "已移除画板"),
        `移除 ${match?.name || reference.label} · ${reference.path}`);
      remove.disabled = busy;
      row.append(remove);
      return row;
    }));
  }

  get batchPicking() {
    return !this.export.hidden && this.exportScope === "batch";
  }

  checkbox(board) {
    if (!this.batchPicking) return null;
    const input = document.createElement("input");
    input.type = "checkbox";
    input.className = "export-check";
    input.title = `选入导出 · ${board.name} · ${board.doc.name}`;
    input.setAttribute("aria-label", input.title);
    const key = boardKey(board).join("/");
    input.checked = this.picked.has(key);
    input.disabled = board.doc.sourceUnverified;
    input.addEventListener("change", () => {
      if (input.checked && this.picked.size >= EXPORT_BATCH_LIMIT) {
        input.checked = false;
        notice(`每批最多导出 ${EXPORT_BATCH_LIMIT} 张画板`);
        return;
      }
      if (input.checked) this.picked.set(key, board);
      else this.picked.delete(key);
      this.renderActions();
    });
    return input;
  }

  exportBoards() {
    if (this.exportScope === "batch") return [...this.picked.values()];
    const board = this.currentBoard();
    return board && !board.doc.sourceUnverified ? [board] : [];
  }

  currentExportSignature(boards = this.exportBoards()) {
    return JSON.stringify([this.project, this.exportScope, this.exportKind, boards.map(boardKey)]);
  }

  renderExport() {
    const batch = this.exportScope === "batch";
    const boards = this.exportBoards();
    const signature = this.currentExportSignature(boards);
    const list = byId("export-items");
    const busy = Boolean(this.exporting);
    if (signature !== this.exportSignature) {
      this.exportSignature = signature;
      this.resetExportResult();
      list.replaceChildren(...boards.map(board => {
        const row = libraryRow(board.name, board.doc.name);
        const meta = row.querySelector("small");
        const source = document.createElement("span");
        source.textContent = source.title = board.doc.name;
        const dimensions = document.createElement("span");
        dimensions.textContent = `${board.record.width} × ${board.record.height} px`;
        meta.replaceChildren(source, dimensions);
        if (batch) {
          const remove = libraryButton("×", () => {
            const index = Array.from(list.children).indexOf(row);
            this.picked.delete(boardKey(board).join("/"));
            this.renderActions();
            this.redraw();
            const next = list.children[Math.min(index, list.children.length - 1)]?.querySelector("button");
            (next || byId("export-scope").querySelector(":checked")).focus();
          }, `取消勾选 ${board.name} · ${board.doc.name}`);
          remove.className = "quiet icon-button";
          row.append(remove);
        }
        return row;
      }));
    }
    if (batch && this.invalidBatch) {
      this.invalidBatch = false;
      displayStatus("export-status", "部分画板已更新，已从批量选择中移除。");
    }
    byId("export-count").textContent = batch ? `已选 ${boards.length} 张画板` : "所选画板";
    list.hidden = !boards.length;
    displayStatus("export-empty", batch ? `在左侧列表勾选画板，每批最多 ${EXPORT_BATCH_LIMIT} 张。` :
      boards.length ? "" : "从画布或左侧列表选择一张画板。");
    byId("export-clear").hidden = !batch || !boards.length;
    byId("export-scope").disabled = busy;
    byId("export-formats").disabled = busy;
    for (const input of byId("export-scope").querySelectorAll("input")) input.checked = input.value === this.exportScope;
    for (const input of byId("export-formats").querySelectorAll("input")) {
      const hidden = batch ? input.value === "png" : input.value === "zip";
      input.closest("label").hidden = input.disabled = hidden;
      input.checked = input.value === this.exportKind;
    }
    byId("export-copy").hidden = this.exportKind !== "png";
    byId("export-copy").disabled = busy || !boards.length;
    const submit = byId("export-submit");
    submit.disabled = busy || !boards.length;
    submit.textContent = busy ? "正在生成…" : EXPORT_LABELS[this.exportKind];
  }

  resetExportResult() {
    displayStatus("export-status", "");
    byId("export-result").hidden = true;
    byId("export-result").open = false;
    byId("export-download").hidden = true;
  }

  async buildExport(kind) {
    const selection = this.exportBoards();
    if (this.exporting || !selection.length) return;
    const project = this.project;
    const signature = this.currentExportSignature(selection);
    const isCurrent = () => signature === this.currentExportSignature();
    this.exporting = true;
    this.resetExportResult();
    this.renderExport();
    displayStatus("export-status", "正在读取画板预览…");
    try {
      const request = api("/api/export", {
        project, kind: kind === "copy" ? "png" : kind, boards: selection.map(boardKey),
      });
      if (kind === "copy") {
        const source = request.then(async result => {
          if (!isCurrent()) throw new Error("所选画板已更改");
          const response = await fetch(result.url);
          if (!response.ok) throw new Error("无法读取参考图");
          return response.blob();
        });
        const desktop = window.webkit?.messageHandlers?.copyReference;
        if (desktop) {
          const blob = await source;
          const encoded = await new Promise((resolve, reject) => {
            const reader = new FileReader();
            reader.onload = () => resolve(reader.result.split(",")[1]);
            reader.onerror = reject;
            reader.readAsDataURL(blob);
          });
          if (!isCurrent()) return;
          await desktop.postMessage(encoded);
        } else if (navigator.clipboard?.write && typeof ClipboardItem !== "undefined") {
          await Promise.all([source, navigator.clipboard.write([new ClipboardItem({ "image/png": source })])]);
        } else {
          await source;
          throw new Error("当前浏览器不支持复制图片，可导出 PNG");
        }
      }
      const result = await request;
      if (!isCurrent()) return;
      const rows = byId("export-results");
      rows.replaceChildren(...result.items.map(item => {
        const size = item.outputWidth ? ` · ${item.outputWidth} × ${item.outputHeight} px` : "";
        return libraryRow(item.name, `${item.path} · ${item.quality}${size}${item.cropped ? " · 超出文档范围" : ""}${item.message ? " · " + item.message : ""}`);
      }));
      byId("export-result").hidden = false;
      const warnings = result.items.filter(item => item.quality.startsWith("低清") || item.quality === "不可用").length;
      const summary = kind === "copy" ? "已复制参考图。" : `已生成 ${result.filename}。`;
      displayStatus("export-status", warnings ? `${summary} ${warnings} 张画板使用了低清预览或无法生成图片。` : summary);
      if (kind !== "copy") {
        const link = byId("export-download");
        link.href = result.url;
        link.download = result.filename;
        link.hidden = false;
        if (!this.export.hidden) link.click();
      }
    } catch (error) {
      if (isCurrent()) displayStatus("export-status", error.message || "导出失败");
    } finally {
      this.exporting = false;
      if (!this.export.hidden) this.renderExport();
    }
  }
}
