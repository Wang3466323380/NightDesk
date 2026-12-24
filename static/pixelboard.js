// Interactive Collaborative Pixel Canvas with Exclusive Per-User Brush Color & Owner-Only Erase

class PixelBoard {
  constructor(canvasEl, onPlaceCallback) {
    this.canvas = canvasEl;
    this.ctx = canvasEl.getContext("2d");
    this.onPlace = onPlaceCallback;
    this.w = 64;
    this.h = 40;
    this.cellSize = 14;
    this.showGrid = true;
    this.tool = "brush"; // brush | erase
    this.selectedColor = "#F5B759";
    this.currentUserId = null;
    this.pixels = new Map(); // "x,y" -> {x, y, color, user_id, nickname, updated_at}
    this.hoverCell = null;
    this.isDrawing = false;
    this.lastDrawnKey = "";
    this.flashCells = new Map();

    this._bindEvents();
  }

  setOwner(userId, brushColor) {
    this.currentUserId = userId;
    if (brushColor) this.selectedColor = brushColor;
  }

  init({ width, height, pixels }) {
    this.w = width || 64;
    this.h = height || 40;
    this.pixels.clear();
    (pixels || []).forEach((p) => {
      if (p.color) this.pixels.set(`${p.x},${p.y}`, p);
    });
    this._resizeCanvas();
    this.render();
  }

  applyPixel(p) {
    const key = `${p.x},${p.y}`;
    if (!p.color) {
      this.pixels.delete(key);
    } else {
      this.pixels.set(key, p);
    }
    this.flashCells.set(key, performance.now());
    this.render();
    setTimeout(() => {
      this.flashCells.delete(key);
      this.render();
    }, 320);
  }

  setZoom(delta) {
    this.cellSize = Math.max(8, Math.min(26, this.cellSize + delta));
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

  _getCellFromEvent(e) {
    const rect = this.canvas.getBoundingClientRect();
    const clientX = e.touches ? e.touches[0].clientX : e.clientX;
    const clientY = e.touches ? e.touches[0].clientY : e.clientY;
    const scaleX = this.canvas.width / rect.width;
    const scaleY = this.canvas.height / rect.height;
    const x = Math.floor(((clientX - rect.left) * scaleX) / this.cellSize);
    const y = Math.floor(((clientY - rect.top) * scaleY) / this.cellSize);
    if (x < 0 || x >= this.w || y < 0 || y >= this.h) return null;
    return { x, y };
  }

  _interactAt(cell, isDrag = false) {
    if (!cell) return;
    const key = `${cell.x},${cell.y}`;
    if (key === this.lastDrawnKey) return;
    this.lastDrawnKey = key;

    if (this.tool === "erase") {
      const existing = this.pixels.get(key);
      if (!existing) return;
      if (this.currentUserId && existing.user_id !== this.currentUserId) {
        if (!isDrag && this.onBlockedErase) {
          this.onBlockedErase(existing);
        }
        return;
      }
      if (this.onPlace) this.onPlace(cell.x, cell.y, "erase");
      return;
    }

    if (this.onPlace) this.onPlace(cell.x, cell.y, this.selectedColor);
  }

  _bindEvents() {
    this.canvas.addEventListener("mousedown", (e) => {
      if (e.button !== 0) return;
      this.isDrawing = true;
      this.lastDrawnKey = "";
      this._interactAt(this._getCellFromEvent(e), false);
    });

    window.addEventListener("mouseup", () => {
      this.isDrawing = false;
      this.lastDrawnKey = "";
    });

    this.canvas.addEventListener("mousemove", (e) => {
      const cell = this._getCellFromEvent(e);
      this.hoverCell = cell;
      if (this.onHoverChange) {
        const meta = cell ? this.pixels.get(`${cell.x},${cell.y}`) : null;
        this.onHoverChange(cell, meta);
      }
      if (this.isDrawing && cell) {
        this._interactAt(cell, true);
      }
      this.render();
    });

    this.canvas.addEventListener("mouseleave", () => {
      this.hoverCell = null;
      if (this.onHoverChange) this.onHoverChange(null, null);
      this.render();
    });

    this.canvas.addEventListener("touchstart", (e) => {
      e.preventDefault();
      this.isDrawing = true;
      this.lastDrawnKey = "";
      const cell = this._getCellFromEvent(e);
      this.hoverCell = cell;
      this._interactAt(cell, false);
    }, { passive: false });

    this.canvas.addEventListener("touchmove", (e) => {
      e.preventDefault();
      const cell = this._getCellFromEvent(e);
      this.hoverCell = cell;
      if (this.isDrawing && cell) this._interactAt(cell, true);
    }, { passive: false });

    this.canvas.addEventListener("touchend", () => {
      this.isDrawing = false;
      this.lastDrawnKey = "";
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

    if (this.showGrid && cs >= 10) {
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

    if (this.hoverCell) {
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
