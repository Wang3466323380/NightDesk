// Unified Pointer Events Collaborative Pixel Canvas
// Supports Browse (pan/pinch-zoom/double-tap reset/long-press inspect) vs Brush/Erase modes,
// same-cell dedup, send queue throttling, exclusive brush color, and owner-only erase.

class PixelBoard {
  constructor(canvasEl, wrapEl, onPlaceCallback) {
    this.canvas = canvasEl;
    this.wrap = wrapEl;
    this.ctx = canvasEl.getContext("2d");
    this.onPlace = onPlaceCallback;

    this.w = 64;
    this.h = 40;
    this.cellSize = 14;
    this.showGrid = true;
    this.tool = "browse"; // Default browse mode prevents accidental drawing on mobile!
    this.selectedColor = "#F5B759";
    this.currentUserId = null;
    this.protectMode = false;

    this.pixels = new Map(); // "x,y" -> {x, y, color, user_id, nickname, updated_at}
    this.hoverCell = null;
    this.flashCells = new Map();

    // Pan & pinch-zoom state
    this.pointers = new Map();
    this.isDrawing = false;
    this.lastDrawnKey = "";
    this.panStart = null;
    this.pinchStartDist = null;
    this.pinchStartCell = 14;
    this.longPressTimer = null;
    this.lastTapTs = 0;

    // Smooth rate-limited queue (dedupes rapid drags)
    this.pendingQueue = [];
    this.queuedKeys = new Set();
    this.queueTimer = null;
    this.blockedUntilTs = 0;

    this._bindEvents();
  }

  setOwner(userId, brushColor) {
    this.currentUserId = userId;
    if (brushColor) this.selectedColor = brushColor;
  }

  setTool(tool) {
    this.tool = tool;
    this.canvas.style.cursor = tool === "browse" ? "grab" : "crosshair";
    this.canvas.style.touchAction = tool === "browse" ? "none" : "none";
    this.render();
  }

  init({ width, height, pixels, protect_mode }) {
    this.w = width || 64;
    this.h = height || 40;
    this.protectMode = Boolean(protect_mode);
    this.pixels.clear();
    (pixels || []).forEach((p) => {
      if (p.color) this.pixels.set(`${p.x},${p.y}`, p);
    });
    this.fitToContainer();
    this.render();
  }

  fitToContainer() {
    if (!this.wrap) return;
    const availW = Math.max(240, this.wrap.clientWidth - 20);
    const ideal = Math.floor(availW / this.w);
    this.cellSize = Math.max(8, Math.min(18, ideal || 12));
    this._resizeCanvas();
    this.render();
  }

  applyPixel(p) {
    const key = `${p.x},${p.y}`;
    if (!p.color) this.pixels.delete(key);
    else this.pixels.set(key, p);
    this.flashCells.set(key, performance.now());
    this.render();
    setTimeout(() => {
      this.flashCells.delete(key);
      this.render();
    }, 320);
  }

  pauseQueue(retryAfterSec) {
    this.blockedUntilTs = Date.now() + Math.max(150, retryAfterSec * 1000);
  }

  setZoom(delta) {
    this.cellSize = Math.max(7, Math.min(28, this.cellSize + delta));
    this._resizeCanvas();
    this.render();
  }

  toggleGrid() {
    this.showGrid = !this.showGrid;
    this.render();
    return this.showGrid;
  }

  _resizeCanvas() {
    this.canvas.width = this.w * this.cellSize;
    this.canvas.height = this.h * this.cellSize;
  }

  _getCellFromPoint(clientX, clientY) {
    const rect = this.canvas.getBoundingClientRect();
    if (!rect.width || !rect.height) return null;
    const scaleX = this.canvas.width / rect.width;
    const scaleY = this.canvas.height / rect.height;
    const x = Math.floor(((clientX - rect.left) * scaleX) / this.cellSize);
    const y = Math.floor(((clientY - rect.top) * scaleY) / this.cellSize);
    if (x < 0 || x >= this.w || y < 0 || y >= this.h) return null;
    return { x, y };
  }

  _enqueuePlace(x, y, color) {
    const key = `${x},${y}:${color}`;
    if (this.queuedKeys.has(key)) return;
    this.queuedKeys.add(key);
    this.pendingQueue.push({ x, y, color, key });
    this._pumpQueue();
  }

  _pumpQueue() {
    if (this.queueTimer) return;
    const step = () => {
      if (!this.pendingQueue.length) {
        this.queueTimer = null;
        return;
      }
      const now = Date.now();
      if (now < this.blockedUntilTs) {
        this.queueTimer = setTimeout(step, Math.min(400, this.blockedUntilTs - now));
        return;
      }
      const item = this.pendingQueue.shift();
      this.queuedKeys.delete(item.key);
      if (this.onPlace) this.onPlace(item.x, item.y, item.color);
      this.queueTimer = setTimeout(step, 55); // ~18 px/sec smooth streaming
    };
    step();
  }

  _interactAt(cell, isDrag = false) {
    if (!cell) return;
    const key = `${cell.x},${cell.y}`;
    if (key === this.lastDrawnKey) return;
    this.lastDrawnKey = key;

    const existing = this.pixels.get(key);
    if (this.tool === "erase") {
      if (!existing) return;
      if (this.currentUserId && existing.user_id !== this.currentUserId) {
        if (!isDrag && this.onBlockedErase) this.onBlockedErase(existing);
        return;
      }
      this._enqueuePlace(cell.x, cell.y, "erase");
      return;
    }

    // Skip local redundant repaint of own same-color pixel
    if (
      existing &&
      this.currentUserId &&
      existing.user_id === this.currentUserId &&
      (existing.color || "").toUpperCase() === (this.selectedColor || "").toUpperCase()
    ) {
      return;
    }

    this._enqueuePlace(cell.x, cell.y, this.selectedColor);
  }

  _clearLongPress() {
    if (this.longPressTimer) {
      clearTimeout(this.longPressTimer);
      this.longPressTimer = null;
    }
  }

  _bindEvents() {
    this.canvas.style.touchAction = "none";
    this.canvas.style.cursor = "grab";

    this.canvas.addEventListener("pointerdown", (e) => {
      if (e.pointerType === "mouse" && e.button !== 0) return;
      this.canvas.setPointerCapture(e.pointerId);
      this.pointers.set(e.pointerId, { x: e.clientX, y: e.clientY });

      // Pinch zoom start with 2 fingers
      if (this.pointers.size === 2) {
        this._clearLongPress();
        this.isDrawing = false;
        const pts = Array.from(this.pointers.values());
        this.pinchStartDist = Math.hypot(pts[0].x - pts[1].x, pts[0].y - pts[1].y);
        this.pinchStartCell = this.cellSize;
        return;
      }

      const cell = this._getCellFromPoint(e.clientX, e.clientY);
      this.hoverCell = cell;

      // Double-tap reset in browse mode
      const now = Date.now();
      if (this.tool === "browse" && now - this.lastTapTs < 280) {
        this.lastTapTs = 0;
        this.fitToContainer();
        return;
      }
      this.lastTapTs = now;

      // Long-press inspect author & coordinates
      this._clearLongPress();
      this.longPressTimer = setTimeout(() => {
        if (cell && this.onHoverChange) {
          const meta = this.pixels.get(`${cell.x},${cell.y}`) || null;
          this.onHoverChange(cell, meta, true);
        }
      }, 450);

      if (this.tool === "browse") {
        this.canvas.style.cursor = "grabbing";
        this.panStart = {
          x: e.clientX,
          y: e.clientY,
          sl: this.wrap ? this.wrap.scrollLeft : 0,
          st: this.wrap ? this.wrap.scrollTop : 0,
        };
      } else {
        this.isDrawing = true;
        this.lastDrawnKey = "";
        this._interactAt(cell, false);
      }
      this.render();
    });

    this.canvas.addEventListener("pointermove", (e) => {
      if (this.pointers.has(e.pointerId)) {
        this.pointers.set(e.pointerId, { x: e.clientX, y: e.clientY });
      }

      if (this.pointers.size === 2 && this.pinchStartDist) {
        const pts = Array.from(this.pointers.values());
        const dist = Math.hypot(pts[0].x - pts[1].x, pts[0].y - pts[1].y);
        const ratio = dist / Math.max(10, this.pinchStartDist);
        const targetCell = Math.max(7, Math.min(28, Math.round(this.pinchStartCell * ratio)));
        if (targetCell !== this.cellSize) {
          this.cellSize = targetCell;
          this._resizeCanvas();
          this.render();
        }
        return;
      }

      const cell = this._getCellFromPoint(e.clientX, e.clientY);
      this.hoverCell = cell;
      if (this.onHoverChange) {
        const meta = cell ? this.pixels.get(`${cell.x},${cell.y}`) : null;
        this.onHoverChange(cell, meta, false);
      }

      if (this.tool === "browse" && this.panStart && this.wrap) {
        const dx = e.clientX - this.panStart.x;
        const dy = e.clientY - this.panStart.y;
        if (Math.hypot(dx, dy) > 6) this._clearLongPress();
        this.wrap.scrollLeft = this.panStart.sl - dx;
        this.wrap.scrollTop = this.panStart.st - dy;
        return;
      }

      if (this.isDrawing && cell) {
        this._clearLongPress();
        this._interactAt(cell, true);
      }
      this.render();
    });

    const endPointer = (e) => {
      this._clearLongPress();
      this.pointers.delete(e.pointerId);
      if (this.pointers.size < 2) this.pinchStartDist = null;
      if (this.pointers.size === 0) {
        this.isDrawing = false;
        this.lastDrawnKey = "";
        this.panStart = null;
        if (this.tool === "browse") this.canvas.style.cursor = "grab";
      }
    };

    this.canvas.addEventListener("pointerup", endPointer);
    this.canvas.addEventListener("pointercancel", endPointer);
    this.canvas.addEventListener("pointerleave", () => {
      if (!this.isDrawing) {
        this.hoverCell = null;
        if (this.onHoverChange) this.onHoverChange(null, null, false);
        this.render();
      }
    });
  }

  render() {
    const ctx = this.ctx;
    const cs = this.cellSize;
    const W = this.canvas.width;
    const H = this.canvas.height;

    ctx.fillStyle = "#0b1124";
    ctx.fillRect(0, 0, W, H);

    for (const p of this.pixels.values()) {
      ctx.fillStyle = p.color;
      ctx.fillRect(p.x * cs, p.y * cs, cs, cs);
    }

    if (this.showGrid && cs >= 9) {
      ctx.strokeStyle = "rgba(148, 163, 184, 0.11)";
      ctx.lineWidth = 1;
      ctx.beginPath();
      for (let x = 0; x <= this.w; x++) {
        ctx.moveTo(x * cs + 0.5, 0);
        ctx.lineTo(x * cs + 0.5, H);
      }
      for (let y = 0; y <= this.h; y++) {
        ctx.moveTo(0, y * cs + 0.5);
        ctx.lineTo(W, y * cs + 0.5);
      }
      ctx.stroke();
    }

    for (const key of this.flashCells.keys()) {
      const [fx, fy] = key.split(",").map(Number);
      ctx.strokeStyle = "#FFFFFF";
      ctx.lineWidth = 2;
      ctx.strokeRect(fx * cs + 1, fy * cs + 1, cs - 2, cs - 2);
    }

    if (this.hoverCell && this.tool !== "browse") {
      const { x, y } = this.hoverCell;
      if (this.tool === "erase") {
        const existing = this.pixels.get(`${x},${y}`);
        const canErase = existing && existing.user_id === this.currentUserId;
        ctx.strokeStyle = canErase ? "#FB7185" : "rgba(148,163,184,0.45)";
      } else {
        ctx.strokeStyle = this.selectedColor || "#FFFFFF";
      }
      ctx.lineWidth = 2;
      ctx.strokeRect(x * cs + 1, y * cs + 1, cs - 2, cs - 2);
    }
  }

  exportPNG(roomName = "nightdesk") {
    const scale = 16;
    const out = document.createElement("canvas");
    out.width = this.w * scale;
    out.height = this.h * scale;
    const octx = out.getContext("2d");
    octx.fillStyle = "#0b1124";
    octx.fillRect(0, 0, out.width, out.height);
    for (const p of this.pixels.values()) {
      octx.fillStyle = p.color;
      octx.fillRect(p.x * scale, p.y * scale, scale, scale);
    }
    const dataUrl = out.toDataURL("image/png");
    const filename = `${roomName}-pixel-art.png`;
    if (window.NightDeskAndroid && typeof window.NightDeskAndroid.savePng === "function") {
      window.NightDeskAndroid.savePng(filename, dataUrl);
      return;
    }
    if (window.pywebview && window.pywebview.api && typeof window.pywebview.api.save_png === "function") {
      window.pywebview.api.save_png(filename, dataUrl);
      return;
    }
    const link = document.createElement("a");
    link.download = filename;
    link.href = dataUrl;
    link.click();
  }
}

window.PixelBoard = PixelBoard;
