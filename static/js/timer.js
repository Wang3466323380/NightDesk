// Server-backed Focus Timer Controller (focus_runs) + Independent Local Break Timer
// Guarantees offline/lockscreen recovery, "waiting for sync" state, and single idempotent settlement.

import { apiRequest } from "./api.js";

export function formatMMSS(totalSec) {
  const s = Math.max(0, Math.floor(totalSec));
  const m = Math.floor(s / 60);
  const r = s % 60;
  return `${String(m).padStart(2, "0")}:${String(r).padStart(2, "0")}`;
}

export function calcRewardPreview(minutes) {
  return Math.min(200, Math.max(0, Number(minutes) || 0) * 10);
}

export class FocusTimerController {
  constructor({ onRender, onSettled, onStatusToast, onWsSend }) {
    this.onRender = onRender;
    this.onSettled = onSettled;
    this.onStatusToast = onStatusToast;
    this.onWsSend = onWsSend;

    this.selectedMin = 25;
    this.selectedMode = "focusing"; // focusing | break
    this.activeRun = null; // Server focus_run dict
    this.breakEndTs = null; // Local break countdown
    this.pendingSync = false;
    this.pendingCancel = false;
    this.settling = false;
    this.tickHandle = null;

    // Silent gift counter accumulated during focus immersion
    this.silentGifts = { likes: 0, coffees: 0 };
  }

  serverNowSec() {
    return window.cyberAudio ? window.cyberAudio.serverNowSec() : Date.now() / 1000;
  }

  isFocusing() {
    return Boolean(this.activeRun && this.activeRun.status === "running");
  }

  isRunning() {
    return this.isFocusing() || Boolean(this.breakEndTs);
  }

  recordSilentGift(kind) {
    if (!this.isFocusing()) return false;
    if (kind === "coffee") this.silentGifts.coffees += 1;
    else this.silentGifts.likes += 1;
    return true;
  }

  consumeSilentGiftSummary() {
    const { likes, coffees } = this.silentGifts;
    this.silentGifts = { likes: 0, coffees: 0 };
    if (!likes && !coffees) return "";
    const parts = [];
    if (coffees) parts.push(`${coffees} 杯咖啡`);
    if (likes) parts.push(`${likes} 个加油`);
    return `☕ 专注期间收到了 ${parts.join(" 和 ")}！`;
  }

  selectPreset(minutes, mode) {
    if (this.isRunning()) {
      if (this.onStatusToast) this.onStatusToast("请先结束当前计时再切换档位");
      return false;
    }
    this.selectedMin = Number(minutes);
    this.selectedMode = mode;
    this._emitRender();
    return true;
  }

  async start(roomId, taskText) {
    if (this.selectedMode === "break") {
      this.breakEndTs = Date.now() / 1000 + this.selectedMin * 60;
      if (this.onWsSend) {
        this.onWsSend({
          type: "status_update",
          status: "break",
          task: (taskText || "课间摸鱼休息").slice(0, 28),
          duration_min: this.selectedMin,
        });
      }
      this._startTicker();
      this._emitRender();
      return;
    }

    const res = await apiRequest("/api/focus/start", {
      method: "POST",
      body: JSON.stringify({
        room_id: roomId,
        minutes: this.selectedMin,
        task: (taskText || "").trim().slice(0, 40),
      }),
    });
    if (res.server_time && window.cyberAudio) {
      window.cyberAudio.updateClockSync(res.server_time, 50);
    }
    this.activeRun = res.run;
    this.pendingSync = false;
    this.pendingCancel = false;
    this.silentGifts = { likes: 0, coffees: 0 };
    this._startTicker();
    this._emitRender();
  }

  async cancel() {
    if (this.breakEndTs) {
      this.breakEndTs = null;
      this._stopTicker();
      if (this.onWsSend) this.onWsSend({ type: "status_update", status: "idle", task: "" });
      this._emitRender();
      return;
    }
    if (!this.activeRun) return;
    this.pendingCancel = true;
    this._emitRender();
    try {
      await apiRequest("/api/focus/cancel", {
        method: "POST",
        body: JSON.stringify({ run_id: this.activeRun.run_id }),
      });
      this.activeRun = null;
      this.pendingSync = false;
      this.pendingCancel = false;
      this._stopTicker();
      this._emitRender();
      if (this.onStatusToast) this.onStatusToast("已取消本轮专注");
    } catch (_) {
      if (this.onStatusToast) this.onStatusToast("网络断开，取消请求待恢复后确认");
    }
  }

  restoreFromServer(focusState) {
    if (!focusState) return;
    if (focusState.server_time && window.cyberAudio) {
      window.cyberAudio.updateClockSync(focusState.server_time, 50);
    }
    const running = focusState.running_run;
    if (running && running.status === "running") {
      this.activeRun = running;
      this.selectedMin = running.minutes;
      this.selectedMode = "focusing";
      this._startTicker();
      const rem = running.ends_at - this.serverNowSec();
      if (rem <= 0) {
        this.pendingSync = true;
        this._emitRender();
        this.settleCurrentRun();
        return;
      }
      this.pendingSync = false;
      this._emitRender();
    } else if (this.activeRun) {
      // Server confirms no longer running (e.g. settled on another tab)
      this.activeRun = null;
      this.pendingSync = false;
      this._stopTicker();
      this._emitRender();
    }
  }

  async settleCurrentRun() {
    if (!this.activeRun || this.settling) return;
    const runId = this.activeRun.run_id;
    this.settling = true;
    this.pendingSync = true;
    this._emitRender();
    try {
      const res = await apiRequest("/api/focus/complete", {
        method: "POST",
        body: JSON.stringify({ run_id: runId }),
      });
      if (res.status === "settled" || res.status === "already_settled") {
        const giftMsg = this.consumeSilentGiftSummary();
        this.activeRun = null;
        this.pendingSync = false;
        this._stopTicker();
        if (window.cyberAudio) window.cyberAudio.playChime();
        if (this.onSettled) this.onSettled(res, giftMsg);
        this._emitRender();
      }
    } catch (err) {
      if (err.status === 409 && err.data && err.data.status === "too_early") {
        // Clock was slightly fast; keep ticking until real ends_at
        if (err.data.server_time && window.cyberAudio) {
          window.cyberAudio.updateClockSync(err.data.server_time, 40);
        }
        this.pendingSync = false;
      } else {
        // Network offline: stay in "已到点，等待同步…" — NEVER fake completion!
        this.pendingSync = true;
      }
      this._emitRender();
    } finally {
      this.settling = false;
    }
  }

  _startTicker() {
    if (this.tickHandle) return;
    this.tickHandle = setInterval(() => this._tick(), 500);
  }

  _stopTicker() {
    if (this.tickHandle) {
      clearInterval(this.tickHandle);
      this.tickHandle = null;
    }
  }

  _tick() {
    if (this.breakEndTs) {
      const rem = this.breakEndTs - Date.now() / 1000;
      if (rem <= 0) {
        this.breakEndTs = null;
        this._stopTicker();
        if (this.onWsSend) this.onWsSend({ type: "status_update", status: "idle", task: "" });
        if (this.onStatusToast) this.onStatusToast("☕ 休息时间结束，准备开启下一轮专注吧！");
      }
      this._emitRender();
      return;
    }

    if (this.activeRun) {
      const rem = this.activeRun.ends_at - this.serverNowSec();
      if (rem <= 0) {
        this.pendingSync = true;
        this._emitRender();
        this.settleCurrentRun();
      } else {
        this._emitRender();
      }
    }
  }

  getDisplayState() {
    if (this.breakEndTs) {
      const rem = Math.max(0, this.breakEndTs - Date.now() / 1000);
      return {
        mode: "break",
        running: true,
        timeText: formatMMSS(rem),
        label: "☕ 正在休息放松...",
        pendingSync: false,
      };
    }
    if (this.activeRun) {
      const rem = Math.max(0, this.activeRun.ends_at - this.serverNowSec());
      let label = `🔥 正在专注 · 完成后 +${this.activeRun.reward} 滴颜料`;
      if (this.pendingCancel) label = "⏳ 正在确认取消...";
      else if (this.pendingSync || rem <= 0) label = "⏳ 已到点，等待同步结算...";
      return {
        mode: "focusing",
        running: true,
        timeText: formatMMSS(rem),
        label,
        pendingSync: this.pendingSync,
        task: this.activeRun.task,
      };
    }
    const reward = calcRewardPreview(this.selectedMin);
    const label =
      this.selectedMode === "break"
        ? "☕ 休息不计入亮灯与排行榜"
        : `完成可获 +${reward} 滴颜料（每轮上限 200 滴${this.selectedMin >= 25 ? " · 可亮宿舍窗🏢" : " · 体验不亮窗"}）`;
    return {
      mode: this.selectedMode,
      running: false,
      timeText: formatMMSS(this.selectedMin * 60),
      label,
      pendingSync: false,
    };
  }

  _emitRender() {
    if (this.onRender) this.onRender(this.getDisplayState());
  }
}
