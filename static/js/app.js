// Main NightDesk v1.1.0 Entry Module (ES Modules, single-bound listeners, zero duplicated engines)

import { apiRequest } from "./api.js";
import { FocusTimerController, formatMMSS } from "./timer.js";
import { copyToClipboard, esc, renderChatMessageEl, renderDormLights, showToast } from "./ui.js";
import { RoomSocketClient } from "./websocket.js";

const ROOM_KEY = "nightdesk_room";
const DANMAKU_PREF_KEY = "nightdesk_danmaku_pref";
const urlRoomParam = new URLSearchParams(location.search).get("room");

const state = {
  user: null,
  rooms: [],
  presets: [],
  currentRoomId: urlRoomParam || localStorage.getItem(ROOM_KEY) || "midnight",
  currentRoomMeta: null,
  roomLights: null,
  lastLightsDate: "",
  pendingUnlockRoomId: null,
  members: [],
  music: null,
  messages: [],
  blockedIds: new Set(),
  leaderboard: { today: [], all_time: [], artists: [] },
  lbMode: "today",
  stageMode: "desks", // desks | pixels (desktop)
  mobileView: "focus", // focus | desks | pixels | chat (< 768px)
  pixelBoard: null,
  danmakuUserPref: localStorage.getItem(DANMAKU_PREF_KEY) !== "0",
  danmakuColor: "#FFFFFF",
  danmakuLane: 0,
  authMode: "login",
  regAvatar: "cat",
  editAvatar: "cat",
  lastCooldownToastTs: 0,
};

const $ = (id) => document.getElementById(id);
const isMobile = () => window.innerWidth < 768;

function buildRoomInviteUrl(roomId) {
  return `${location.origin}/?room=${encodeURIComponent(roomId)}`;
}

function isDanmakuEffective() {
  if (!state.danmakuUserPref) return false;
  if (timer.isFocusing()) return false; // Immersion mode pauses danmaku without overwriting user preference!
  return true;
}

function syncDanmakuButton() {
  const btn = $("btn-toggle-danmaku");
  if (!btn) return;
  if (!state.danmakuUserPref) {
    btn.textContent = "🔕 弹幕: 关";
  } else if (timer.isFocusing()) {
    btn.textContent = "🌙 专注静默";
  } else {
    btn.textContent = "💬 弹幕: 开";
  }
}

// ---- WebSocket Client ----
const socket = new RoomSocketClient({
  onEvent: (data) => handleWsEvent(data),
  onStatusChange: (status) => {
    const dot = $("conn-status-dot");
    if (!dot) return;
    dot.className = `conn-dot ${status}`;
    if (status === "replaced") {
      showToast("⚠️ 账号已在另一标签页进入此房，本页已暂停自动重连");
    }
  },
  onAuthLost: () => {
    state.user = null;
    updateUserChip();
    $("auth-modal").classList.remove("hidden");
  },
  onRoomForbidden: (rid) => {
    attemptEnterRoom(rid);
  },
  onRoomMissing: () => {
    showToast("房间已不存在，已为你返回默认自习室");
    attemptEnterRoom("midnight");
  },
});

// ---- Focus Timer Controller ----
const timer = new FocusTimerController({
  onWsSend: (p) => socket.send(p),
  onStatusToast: (msg) => showToast(msg),
  onRender: (d) => {
    $("timer-display").textContent = d.timeText;
    $("timer-display").classList.toggle("focusing", d.mode === "focusing" && d.running);
    $("timer-status-label").textContent = d.label;
    $("btn-timer-start").classList.toggle("hidden", d.running);
    $("btn-timer-stop").classList.toggle("hidden", !d.running);
    $("btn-timer-start").textContent = state.timerBtnText || (d.mode === "break" ? "☕ 开始休息" : "▶ 开始专注");
    if (d.running && d.task && !$("task-input").value) {
      $("task-input").value = d.task;
    }

    // Mobile mini sticky bar
    const mini = $("mobile-mini-timer");
    if (mini) {
      $("mobile-mini-time").textContent = d.running ? `${d.mode === "focusing" ? "🔥" : "☕"} ${d.timeText}` : `🍅 ${d.timeText}`;
    }

    // Immersion class
    document.body.classList.toggle("immersion-mode", d.mode === "focusing" && d.running);
    if (d.mode === "focusing" && d.running) {
      $("danmaku-layer").innerHTML = "";
    }
    syncDanmakuButton();
  },
  onSettled: (res, giftSummary) => {
    if (res.user) {
      state.user = res.user;
      updateUserChip();
      loadMyStats();
    }
    const r = res.receipt;
    if (r) {
      showToast(`🎉 专注结算成功！+${r.minutes} 分钟 · +${r.reward} 滴颜料🎨`);
    }
    if (giftSummary) {
      setTimeout(() => showToast(giftSummary), 1200);
    }
    if (res.room_lights) {
      state.roomLights = res.room_lights;
      state.lastLightsDate = res.room_lights.date;
      renderDormLights($("dorm-lights-box"), state.roomLights);
    }
  },
});

// ---- Clock & Midnight Beijing Date Rollover Check ----
function updateClock() {
  const now = new Date();
  $("live-clock").textContent = now.toLocaleTimeString("zh-CN", { hour12: false });
  // Check Beijing midnight rollover once per minute
  if (now.getSeconds() === 2 && state.user && state.currentRoomId && state.lastLightsDate) {
    const cnDate = new Date(Date.now() + 8 * 3600 * 1000).toISOString().slice(0, 10);
    if (cnDate !== state.lastLightsDate) {
      refreshRoomLights();
    }
  }
}
setInterval(updateClock, 1000);
updateClock();

async function refreshRoomLights() {
  if (!state.user || !state.currentRoomId) return;
  try {
    const data = await apiRequest(`/api/rooms/${encodeURIComponent(state.currentRoomId)}/lights`);
    if (data.room_lights) {
      state.roomLights = data.room_lights;
      state.lastLightsDate = data.room_lights.date;
      renderDormLights($("dorm-lights-box"), state.roomLights);
    }
  } catch (_) {}
}

// Foreground recovery (lockscreen / background wake)
document.addEventListener("visibilitychange", async () => {
  if (document.visibilityState !== "visible" || !state.user) return;
  try {
    const focusState = await apiRequest("/api/focus/current");
    timer.restoreFromServer(focusState);
    refreshRoomLights();
    if (socket.isOpen()) {
      socket.send({ type: "ping", client_ts: Date.now() });
    }
  } catch (_) {}
});

// ---- Avatar Picker ----
function renderAvatarPicker(containerId, selectedKey, onSelect) {
  const box = $(containerId);
  box.innerHTML = Object.entries(window.AVATARS)
    .map(([key, av]) => {
      const cls = key === selectedKey ? "avatar-option selected" : "avatar-option";
      return `<div class="${cls}" data-av="${key}" title="${av.name}">${window.renderAvatar(key, "sm")}</div>`;
    })
    .join("");
  box.querySelectorAll(".avatar-option").forEach((el) => {
    el.onclick = () => {
      onSelect(el.dataset.av);
      renderAvatarPicker(containerId, el.dataset.av, onSelect);
    };
  });
}

// ---- Auth Modal ----
function setAuthMode(mode) {
  state.authMode = mode;
  $("tab-login").classList.toggle("active", mode === "login");
  $("tab-register").classList.toggle("active", mode === "register");
  $("register-extra").classList.toggle("hidden", mode !== "register");
  $("btn-auth-submit").textContent = mode === "login" ? "进入自习室 →" : "注册并入座 →";
  $("auth-error").textContent = "";
}

$("tab-login").onclick = () => setAuthMode("login");
$("tab-register").onclick = () => setAuthMode("register");
$("btn-open-auth").onclick = () => $("auth-modal").classList.remove("hidden");

async function submitAuth() {
  const username = $("auth-username").value.trim();
  const password = $("auth-password").value;
  $("auth-error").textContent = "";
  if (!username || !password) {
    $("auth-error").textContent = "请填写用户名和密码";
    return;
  }
  try {
    let data;
    if (state.authMode === "login") {
      data = await apiRequest("/api/login", { method: "POST", body: JSON.stringify({ username, password }) });
    } else {
      data = await apiRequest("/api/register", {
        method: "POST",
        body: JSON.stringify({
          username,
          password,
          nickname: $("auth-nickname").value.trim() || username,
          bio: $("auth-bio").value.trim() || "今天也要好好专注！",
          avatar: state.regAvatar,
          invite_code: ($("auth-invite-code")?.value || "").trim(),
        }),
      });
    }
    state.user = data.user;
    $("auth-modal").classList.add("hidden");
    updateUserChip();
    await loadRooms();
    await attemptEnterRoom(state.currentRoomId);
    loadMyStats();
    showToast(`欢迎入座，${state.user.nickname}！`);
  } catch (err) {
    $("auth-error").textContent = err.message;
  }
}

$("btn-auth-submit").onclick = submitAuth;
$("auth-password").addEventListener("keydown", (e) => {
  if (e.key === "Enter") submitAuth();
});

function updateUserChip() {
  if (!state.user) {
    $("user-chip").classList.add("hidden");
    $("btn-open-auth").classList.remove("hidden");
    $("btn-open-admin").classList.add("hidden");
    return;
  }
  $("user-chip").classList.remove("hidden");
  $("btn-open-auth").classList.add("hidden");
  $("btn-open-admin").classList.toggle("hidden", !state.user.is_admin);
  $("user-chip-avatar").innerHTML = window.renderAvatar(state.user.avatar, "sm");
  $("user-chip-name").textContent = state.user.nickname;
  $("user-chip-level").textContent = `Lv.${state.user.level_info.level} ${state.user.level_info.title}`;
  $("paint-charge-count").textContent = state.user.paint_charges ?? 0;
  const bc = state.user.brush_color || "#F5B759";
  if ($("my-brush-swatch")) $("my-brush-swatch").style.background = bc;
  if ($("my-brush-hex")) $("my-brush-hex").textContent = bc;
  if (state.pixelBoard) state.pixelBoard.setOwner(state.user.id, bc);
}

// ---- Profile / Mobile Hub Modal ----
$("user-chip").onclick = () => {
  if (!state.user) return;
  $("edit-nickname").value = state.user.nickname;
  $("edit-bio").value = state.user.bio;
  state.editAvatar = state.user.avatar;
  renderAvatarPicker("edit-avatar-picker", state.editAvatar, (k) => (state.editAvatar = k));
  $("profile-error").textContent = "";
  $("profile-modal").classList.remove("hidden");
};
$("btn-close-profile").onclick = () => $("profile-modal").classList.add("hidden");

$("btn-mobile-open-rank").onclick = () => {
  $("profile-modal").classList.add("hidden");
  setMobileView("chat");
  activateSidebarTab("rank");
};
$("btn-mobile-open-me").onclick = () => {
  $("profile-modal").classList.add("hidden");
  setMobileView("chat");
  activateSidebarTab("me");
};

$("btn-save-profile").onclick = async () => {
  try {
    const data = await apiRequest("/api/me", {
      method: "PUT",
      body: JSON.stringify({
        nickname: $("edit-nickname").value.trim(),
        bio: $("edit-bio").value.trim(),
        avatar: state.editAvatar,
      }),
    });
    state.user = data.user;
    updateUserChip();
    loadMyStats();
    $("profile-modal").classList.add("hidden");
    showToast("✨ 人设资料已更新！");
  } catch (err) {
    $("profile-error").textContent = err.message;
  }
};

$("btn-logout").onclick = async () => {
  try { await apiRequest("/api/logout", { method: "POST" }); } catch (_) {}
  socket.disconnect();
  state.user = null;
  $("profile-modal").classList.add("hidden");
  updateUserChip();
  $("auth-modal").classList.remove("hidden");
};

// ---- Rooms List & Navigation ----
async function loadRooms() {
  try {
    const data = await apiRequest("/api/rooms");
    state.rooms = data.rooms || [];
    state.presets = data.presets || [];
    renderRoomPills();
    renderPresetTracks();
  } catch (_) {}
}

function renderRoomPills() {
  const box = $("room-pills");
  const list = [...state.rooms];
  if (
    state.currentRoomMeta &&
    state.currentRoomMeta.is_hidden &&
    !list.some((r) => r.id === state.currentRoomMeta.id)
  ) {
    list.push({ ...state.currentRoomMeta, online_count: state.members.length });
  }
  const pills = list
    .map((r) => {
      const active = r.id === state.currentRoomId ? "active" : "";
      const lockIcon = r.has_password ? "🔒 " : "";
      const hiddenIcon = r.is_hidden ? "👁️ " : "";
      return `
        <button class="room-pill ${active}" data-room="${esc(r.id)}">
          <span class="pill-dot"></span>
          <span>${hiddenIcon}${lockIcon}${esc(r.name)}</span>
          <span style="opacity:0.7;font-size:11px;">(${r.online_count})</span>
        </button>`;
    })
    .join("");
  box.innerHTML =
    pills +
    `<button class="room-pill create-btn" id="btn-open-join-link">🚪 链接进房</button>` +
    `<button class="room-pill create-btn" id="btn-create-room">+ 新建房间</button>`;

  box.querySelectorAll("[data-room]").forEach((btn) => {
    btn.onclick = () => {
      const rid = btn.dataset.room;
      if (rid !== state.currentRoomId) attemptEnterRoom(rid);
    };
  });
  const joinLinkBtn = $("btn-open-join-link");
  if (joinLinkBtn) {
    joinLinkBtn.onclick = () => {
      if (!state.user) return $("auth-modal").classList.remove("hidden");
      $("join-link-input").value = "";
      $("join-link-error").textContent = "";
      $("join-link-modal").classList.remove("hidden");
      setTimeout(() => $("join-link-input").focus(), 50);
    };
  }
  const createBtn = $("btn-create-room");
  if (createBtn) {
    createBtn.onclick = () => {
      if (!state.user) return $("auth-modal").classList.remove("hidden");
      $("room-error").textContent = "";
      $("room-modal").classList.remove("hidden");
    };
  }
}

async function attemptEnterRoom(roomId) {
  if (!state.user) {
    state.currentRoomId = roomId;
    $("auth-modal").classList.remove("hidden");
    return;
  }
  try {
    const info = await apiRequest(`/api/rooms/${encodeURIComponent(roomId)}/info`);
    const room = info.room;
    if (room.has_password && !room.unlocked) {
      state.pendingUnlockRoomId = room.id;
      $("unlock-room-name").textContent = `房间「${room.name}」已开启密码保护，请输入密码加入：`;
      $("unlock-password-input").value = "";
      $("unlock-error").textContent = "";
      $("unlock-modal").classList.remove("hidden");
      setTimeout(() => $("unlock-password-input").focus(), 50);
      return;
    }
    state.currentRoomId = room.id;
    state.currentRoomMeta = room;
    localStorage.setItem(ROOM_KEY, room.id);
    history.replaceState(null, "", `/?room=${encodeURIComponent(room.id)}`);
    renderRoomPills();
    socket.connect(room.id);
  } catch (err) {
    showToast(err.message || "无法进入该房间，已为你切回默认房");
    if (roomId !== "midnight") await attemptEnterRoom("midnight");
  }
}

$("btn-close-unlock").onclick = () => {
  $("unlock-modal").classList.add("hidden");
  state.pendingUnlockRoomId = null;
  if (!socket.isOpen()) attemptEnterRoom("midnight");
};

async function submitUnlockRoom() {
  const rid = state.pendingUnlockRoomId;
  const pwd = $("unlock-password-input").value.trim();
  if (!rid || !pwd) {
    $("unlock-error").textContent = "请输入密码";
    return;
  }
  try {
    await apiRequest(`/api/rooms/${encodeURIComponent(rid)}/unlock`, {
      method: "POST",
      body: JSON.stringify({ password: pwd }),
    });
    $("unlock-modal").classList.add("hidden");
    state.pendingUnlockRoomId = null;
    await loadRooms();
    await attemptEnterRoom(rid);
    showToast("🔓 密码验证通过，欢迎入座！");
  } catch (err) {
    $("unlock-error").textContent = err.message;
  }
}
$("btn-submit-unlock").onclick = submitUnlockRoom;
$("unlock-password-input").addEventListener("keydown", (e) => {
  if (e.key === "Enter") submitUnlockRoom();
});

// ---- Join by Link / Room ID ----
function extractRoomIdFromInput(raw) {
  const text = String(raw || "").trim();
  if (!text) return "";
  const match = text.match(/[?&]room=([A-Za-z0-9_-]{2,40})/);
  if (match) return match[1];
  const tokenMatch = text.match(/\b(room_[A-Za-z0-9_-]{4,24}|midnight|lofi|finals)\b/);
  if (tokenMatch) return tokenMatch[1];
  if (/^[A-Za-z0-9_-]{2,40}$/.test(text)) return text;
  return "";
}

$("btn-close-join-link").onclick = () => $("join-link-modal").classList.add("hidden");
$("btn-paste-join-link").onclick = async () => {
  try {
    if (navigator.clipboard && navigator.clipboard.readText) {
      const txt = await navigator.clipboard.readText();
      if (txt) {
        $("join-link-input").value = txt;
        $("join-link-error").textContent = "";
        return;
      }
    }
  } catch (_) {}
  showToast("请直接在输入框内长按粘贴（或按 Ctrl+V）");
};

async function submitJoinByLink() {
  const rid = extractRoomIdFromInput($("join-link-input").value);
  if (!rid) {
    $("join-link-error").textContent = "未识别到有效的房间链接或房号";
    return;
  }
  $("join-link-error").textContent = "";
  try {
    await apiRequest(`/api/rooms/${encodeURIComponent(rid)}/info`);
    $("join-link-modal").classList.add("hidden");
    await attemptEnterRoom(rid);
  } catch (err) {
    $("join-link-error").textContent = err.message || "找不到这个房间";
  }
}
$("btn-submit-join-link").onclick = submitJoinByLink;
$("join-link-input").addEventListener("keydown", (e) => {
  if (e.key === "Enter") submitJoinByLink();
});

// ---- Invite Modal ----
function openInviteModal(roomId = state.currentRoomId, roomMeta = state.currentRoomMeta) {
  const url = buildRoomInviteUrl(roomId);
  const name = roomMeta ? roomMeta.name : $("room-title").textContent;
  const tags = [];
  if (roomMeta && roomMeta.is_hidden) tags.push("👁️ 隐藏房间（不列出，持链接可进入）");
  if (roomMeta && roomMeta.has_password) tags.push("🔒 密码保护（别忘了把密码也发给好友）");
  $("invite-room-meta").textContent = `当前房间：${name}${tags.length ? " · " + tags.join(" · ") : ""}`;
  $("invite-link-input").value = url;
  if ($("invite-roomid-input")) $("invite-roomid-input").value = roomId;
  $("invite-modal").classList.remove("hidden");
  $("invite-link-input").select();
}

$("btn-invite-friend").onclick = () => openInviteModal();
$("btn-close-invite").onclick = () => $("invite-modal").classList.add("hidden");
$("btn-copy-link").onclick = async () => {
  const ok = await copyToClipboard($("invite-link-input").value);
  showToast(ok ? "✅ 房间直达链接已复制到剪贴板！" : "复制受限，请直接选中上方链接或房号手动复制");
};
$("btn-copy-invite-text").onclick = async () => {
  const url = $("invite-link-input").value;
  const name = state.currentRoomMeta ? state.currentRoomMeta.name : "夜航自习室";
  const text = `🌙 快来「${name}」一起亮灯自习、听歌、共创像素画！点此打开或复制到客户端「🚪 链接进房」：${url}`;
  const ok = await copyToClipboard(text);
  showToast(ok ? "💌 邀请文案已复制，快发给室友吧！" : "复制受限，请直接选中上方链接复制");
};

// ---- Create Room Modal ----
$("btn-close-room").onclick = () => $("room-modal").classList.add("hidden");
$("btn-submit-room").onclick = async () => {
  try {
    const isHidden = $("new-room-hidden").checked;
    const pwd = $("new-room-password").value.trim();
    const protectMode = $("new-room-protect") ? $("new-room-protect").checked : false;
    const data = await apiRequest("/api/rooms", {
      method: "POST",
      body: JSON.stringify({
        name: $("new-room-name").value.trim(),
        description: $("new-room-desc").value.trim(),
        theme: $("new-room-theme").value,
        password: pwd,
        is_hidden: isHidden,
        protect_mode: protectMode,
      }),
    });
    $("room-modal").classList.add("hidden");
    $("new-room-name").value = "";
    $("new-room-desc").value = "";
    $("new-room-password").value = "";
    $("new-room-hidden").checked = false;
    if ($("new-room-protect")) $("new-room-protect").checked = false;
    await loadRooms();
    await attemptEnterRoom(data.room.id);
    showToast(`🚪 已创建并进入「${data.room.name}」`);
    if (isHidden || pwd) openInviteModal(data.room.id, data.room);
  } catch (err) {
    $("room-error").textContent = err.message;
  }
};

// ---- Admin Dashboard ----
async function loadAdminDashboard() {
  const box = $("admin-content");
  box.innerHTML = `<div style="text-align:center;color:var(--text-muted);padding:20px;">加载中...</div>`;
  try {
    const data = await apiRequest("/api/admin/overview");
    const roomsHtml = data.rooms
      .map(
        (r) => `
        <div class="admin-item">
          <div style="min-width:0;flex:1;">
            <div style="font-size:14px;font-weight:700;display:flex;align-items:center;gap:6px;flex-wrap:wrap;">
              <span>${esc(r.name)}</span>
              ${r.is_hidden ? '<span class="room-badge hidden-tag">👁️ 隐藏房</span>' : ""}
              ${r.has_password ? '<span class="room-badge lock-tag">🔒 密码房</span>' : ""}
              ${r.protect_mode ? '<span class="room-badge">🛡️ 协作保护</span>' : ""}
            </div>
            <div style="font-size:11px;color:var(--text-muted);margin-top:3px;">
              创建者：${esc(r.creator_name)} · 在线 ${r.online_count} 人 · 像素 ${r.pixel_count} 格
            </div>
          </div>
          <div style="display:flex;gap:6px;flex-wrap:wrap;">
            <button class="btn btn-sm btn-primary" data-admin-enter="${esc(r.id)}">进入</button>
            <button class="btn btn-sm" data-admin-copy="${esc(r.id)}">🔗 链接</button>
            ${r.is_default ? "" : `<button class="btn btn-sm btn-danger" data-admin-del="${esc(r.id)}" data-admin-name="${esc(r.name)}">删除</button>`}
          </div>
        </div>`
      )
      .join("");

    const invitesHtml = (data.invites || [])
      .map(
        (inv) => `
        <div class="admin-item" style="padding:7px 10px;">
          <span style="font-family:monospace;font-weight:700;">${esc(inv.code)}</span>
          <span style="font-size:11px;color:var(--text-muted);">已用 ${inv.used_count}/${inv.max_uses} ${inv.revoked ? "· 已撤销" : ""}</span>
          ${inv.revoked ? "" : `<button class="btn btn-sm btn-danger" data-revoke-inv="${esc(inv.code)}">撤销</button>`}
        </div>`
      )
      .join("");

    const usersHtml = data.users
      .map(
        (u) => `
        <div class="admin-item" style="padding:8px 10px;">
          <div style="display:flex;align-items:center;gap:8px;">
            ${window.renderAvatar(u.avatar, "sm")}
            <div>
              <div style="font-size:13px;font-weight:600;display:flex;align-items:center;gap:6px;">
                <span class="brush-dot-sm" style="background:${esc(u.brush_color || "#F5B759")}"></span>
                <span>${esc(u.nickname)}</span>
                <span style="font-size:11px;color:var(--text-muted);">(@${esc(u.username)})</span>
                ${u.is_admin ? '<span class="room-badge">管理员</span>' : ""}
              </div>
              <div style="font-size:11px;color:var(--text-muted);">专注 ${u.total_focus_minutes}m · 像素 ${u.pixels_placed} 格</div>
            </div>
          </div>
        </div>`
      )
      .join("");

    box.innerHTML = `
      <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;">
        <div style="font-size:13px;font-weight:700;">🎟️ 注册邀请码（可绕过同宿舍共享 IP 限速）</div>
        <button class="btn btn-sm btn-mint" id="btn-gen-invite">+ 生成邀请码</button>
      </div>
      <div style="display:flex;flex-direction:column;gap:6px;">${invitesHtml || '<div style="font-size:12px;color:var(--text-muted);">暂无邀请码</div>'}</div>
      <div style="font-size:13px;font-weight:700;">🚪 全部房间（共 ${data.rooms.length} 间，含所有隐藏房）</div>
      <div style="display:flex;flex-direction:column;gap:8px;">${roomsHtml}</div>
      <div style="font-size:13px;font-weight:700;">👥 全部注册成员（共 ${data.users.length} 人）</div>
      <div style="display:flex;flex-direction:column;gap:6px;max-height:200px;overflow-y:auto;">${usersHtml}</div>
    `;

    $("btn-gen-invite").onclick = async () => {
      try {
        const inv = await apiRequest("/api/admin/invites", { method: "POST", body: JSON.stringify({ max_uses: 20 }) });
        await copyToClipboard(inv.code);
        showToast(`🎟️ 已生成并复制邀请码：${inv.code}`);
        loadAdminDashboard();
      } catch (err) {
        showToast(err.message);
      }
    };
    box.querySelectorAll("[data-revoke-inv]").forEach((btn) => {
      btn.onclick = async () => {
        await apiRequest(`/api/admin/invites/${encodeURIComponent(btn.dataset.revokeInv)}`, { method: "DELETE" });
        showToast("已撤销邀请码");
        loadAdminDashboard();
      };
    });
    box.querySelectorAll("[data-admin-enter]").forEach((btn) => {
      btn.onclick = () => {
        $("admin-modal").classList.add("hidden");
        attemptEnterRoom(btn.dataset.adminEnter);
      };
    });
    box.querySelectorAll("[data-admin-copy]").forEach((btn) => {
      btn.onclick = async () => {
        const ok = await copyToClipboard(buildRoomInviteUrl(btn.dataset.adminCopy));
        showToast(ok ? "✅ 该房间直达链接已复制！" : "复制失败");
      };
    });
    box.querySelectorAll("[data-admin-del]").forEach((btn) => {
      btn.onclick = async () => {
        if (!confirm(`确定删除房间「${btn.dataset.adminName}」及其画板数据吗？`)) return;
        try {
          await apiRequest(`/api/admin/rooms/${encodeURIComponent(btn.dataset.adminDel)}`, { method: "DELETE" });
          showToast("🗑️ 房间已删除");
          await loadRooms();
          loadAdminDashboard();
        } catch (err) {
          showToast(err.message);
        }
      };
    });
  } catch (err) {
    box.innerHTML = `<div class="error-text">${esc(err.message)}</div>`;
  }
}

$("btn-open-admin").onclick = () => {
  $("admin-modal").classList.remove("hidden");
  loadAdminDashboard();
};
$("btn-close-admin").onclick = () => $("admin-modal").classList.add("hidden");

// ---- WebSocket Events ----
function handleWsEvent(data) {
  if (data.type === "init") {
    applyRoomHeader(data.room);
    state.members = data.members || [];
    state.presets = data.presets || state.presets;
    state.music = data.music;
    state.leaderboard = data.leaderboard || state.leaderboard;
    state.messages = data.messages || [];
    state.blockedIds = new Set(data.blocked_ids || []);
    state.roomLights = data.room_lights;
    if (data.room_lights) {
      state.lastLightsDate = data.room_lights.date;
      renderDormLights($("dorm-lights-box"), data.room_lights);
    }
    if (data.focus) timer.restoreFromServer(data.focus);
    renderDesks();
    renderAllMessages();
    renderLeaderboard();
    renderPresetTracks();
    updateMusicUI(data.music, data.server_time);
    if (data.canvas && state.pixelBoard) {
      state.pixelBoard.init(data.canvas);
      updatePixelRuleText(data.canvas.protect_mode);
      updatePixelCountBadge();
    }
    loadRooms();
  } else if (data.type === "members_sync") {
    state.members = data.members || [];
    renderDesks();
    if (data.notice && !timer.isFocusing()) showToast(data.notice);
    loadRooms();
  } else if (data.type === "pixel_update") {
    if (state.pixelBoard && data.pixel) {
      state.pixelBoard.applyPixel(data.pixel);
      updatePixelCountBadge();
    }
    if (state.user && data.user_id === state.user.id) {
      state.user.paint_charges = data.paint_charges;
      state.user.pixels_placed = data.pixels_placed;
      $("paint-charge-count").textContent = data.paint_charges;
    }
  } else if (data.type === "pixel_noop") {
    if (state.user) {
      state.user.paint_charges = data.paint_charges;
      $("paint-charge-count").textContent = data.paint_charges;
    }
  } else if (data.type === "pixel_cooldown") {
    if (state.pixelBoard) state.pixelBoard.pauseQueue(data.retry_after || 1);
    const now = Date.now();
    if (now - state.lastCooldownToastTs > 1500) {
      state.lastCooldownToastTs = now;
      const msg =
        data.reason === "rate"
          ? `⏳ 画得太快啦，请稍等 ${data.retry_after}s`
          : `⏳ 无冷却颜料已用完，请稍等 ${data.retry_after}s（完成番茄钟可赚大量颜料！）`;
      showToast(msg);
    }
  } else if (data.type === "pixel_error" || data.type === "rate_limit" || data.type === "upgrade_required" || data.type === "notice") {
    showToast(`💡 ${data.detail}`);
  } else if (data.type === "new_message") {
    state.messages.push(data.message);
    appendMessage(data.message);
    if (data.message.msg_type === "danmaku" && !state.blockedIds.has(data.message.user_id)) {
      launchDanmaku(`${data.message.nickname}: ${data.message.content}`, data.message.color);
    }
  } else if (data.type === "message_deleted") {
    state.messages = state.messages.filter((m) => m.id !== data.message_id);
    const node = document.querySelector(`[data-msg-id="${data.message_id}"]`);
    if (node) node.remove();
  } else if (data.type === "focus_completed") {
    if (data.message) {
      state.messages.push(data.message);
      appendMessage(data.message);
      launchDanmaku(data.message.content, "#8DE8C5");
    }
    if (data.room_lights) {
      state.roomLights = data.room_lights;
      state.lastLightsDate = data.room_lights.date;
      renderDormLights($("dorm-lights-box"), data.room_lights);
    }
    if (data.leaderboard) {
      state.leaderboard = data.leaderboard;
      renderLeaderboard();
    }
    if (state.user && data.user && data.user.id === state.user.id) {
      state.user = data.user;
      updateUserChip();
      loadMyStats();
    }
  } else if (data.type === "interaction") {
    const isTargetSelf = state.user && data.target_user_id === state.user.id;
    if (isTargetSelf && timer.recordSilentGift(data.kind)) {
      // Silently accumulated during focus immersion; summarized upon completion!
      return;
    }
    const text = data.kind === "coffee" ? "☕ +1 咖啡" : "⚡ +1 加油";
    spawnDeskBurst(data.target_user_id, text);
    if (!timer.isFocusing()) {
      showToast(`${data.from_nickname} 给 ${data.target_nickname} 送了 ${data.kind === "coffee" ? "一杯咖啡 ☕" : "一个加油点赞 👍"}`);
    }
  } else if (data.type === "music_sync") {
    state.music = data.music;
    updateMusicUI(data.music, data.server_time);
    if (!timer.isFocusing()) {
      showToast(`🎵 ${data.music.dj_nickname} 切换了房间频道：${data.music.track_title}`);
    }
  }
}

function applyRoomHeader(room) {
  if (!room) return;
  state.currentRoomMeta = room;
  let badges = "";
  if (room.is_hidden) badges += ` <span class="room-badge hidden-tag">👁️ 隐藏房</span>`;
  if (room.has_password) badges += ` <span class="room-badge lock-tag">🔒 密码房</span>`;
  $("room-title").innerHTML = `${esc(room.name)}${badges}`;
  $("room-desc").textContent = room.description;
  document.body.classList.remove("theme-night", "theme-cafe", "theme-neon");
  document.body.classList.add(`theme-${room.theme || "night"}`);
  renderRoomPills();
}

// ---- Desks ----
function renderDesks() {
  $("online-count-badge").textContent = `(${state.members.length})`;
  const mobBadge = $("mob-online-count");
  if (mobBadge) mobBadge.textContent = String(state.members.length);

  const grid = $("desk-grid");
  let html = "";
  const nowSec = window.cyberAudio ? window.cyberAudio.serverNowSec() : Date.now() / 1000;

  for (const m of state.members) {
    const isSelf = state.user && m.user_id === state.user.id;
    const cardCls = ["desk-card", m.status === "focusing" ? "focusing" : "", isSelf ? "is-self" : ""].join(" ");
    let statusText = "☕ 在线摸鱼";
    if (m.status === "focusing") {
      const rem = m.timer_end_ts ? Math.max(0, m.timer_end_ts - nowSec) : 0;
      statusText = `🔥 专注中 · <span class="live-rem" data-end="${m.timer_end_ts || 0}">${formatMMSS(rem)}</span>`;
    } else if (m.status === "break") {
      const rem = m.timer_end_ts ? Math.max(0, m.timer_end_ts - nowSec) : 0;
      statusText = `💤 休息中 · <span class="live-rem" data-end="${m.timer_end_ts || 0}">${formatMMSS(rem)}</span>`;
    }

    html += `
      <div class="${cardCls}" data-uid="${m.user_id}">
        <div class="desk-top">
          ${window.renderAvatar(m.avatar)}
          <div class="desk-info">
            <div class="desk-name-row">
              <span class="brush-dot-sm" style="background:${esc(m.brush_color || "#F5B759")}" title="TA的专属像素画笔色"></span>
              <span class="desk-name">${esc(m.nickname)}${isSelf ? " (我)" : ""}</span>
              <span class="level-tag">Lv.${m.level_info.level}</span>
            </div>
            <div class="desk-bio" title="${esc(m.bio)}">${esc(m.bio)}</div>
          </div>
        </div>
        <div class="status-pill ${m.status}"><span>${statusText}</span></div>
        <div class="desk-task">📌 ${esc(m.task || "准备开始今天的目标...")}</div>
        <div class="desk-footer">
          <span>今日 ${m.today_focus_minutes}m</span>
          <div class="desk-actions">
            <button class="micro-btn" data-interact="like" data-target="${m.user_id}" ${isSelf ? "disabled" : ""} title="给TA点赞加油">👍 ${m.likes_received}</button>
            <button class="micro-btn" data-interact="coffee" data-target="${m.user_id}" ${isSelf ? "disabled" : ""} title="请TA喝杯咖啡">☕ ${m.coffees_received}</button>
          </div>
        </div>
      </div>`;
  }

  html += `
    <div class="desk-card empty-seat" id="btn-empty-seat-invite" title="点击生成本房间邀请链接">
      <div style="font-size:24px;margin-bottom:6px;">🪑 +</div>
      <div style="font-weight:600;color:var(--text-main);">邀请好友入座</div>
      <div style="font-size:11px;margin-top:4px;">点击生成直达链接并复制</div>
    </div>`;
  grid.innerHTML = html;

  const inviteSeat = $("btn-empty-seat-invite");
  if (inviteSeat) inviteSeat.onclick = () => openInviteModal();

  grid.querySelectorAll("[data-interact]").forEach((btn) => {
    btn.onclick = () => {
      if (btn.disabled) return;
      socket.send({
        type: "interact",
        kind: btn.dataset.interact,
        target_user_id: Number(btn.dataset.target),
      });
    };
  });
  renderRoomColorLegend();
}

setInterval(() => {
  const nowSec = window.cyberAudio ? window.cyberAudio.serverNowSec() : Date.now() / 1000;
  document.querySelectorAll(".live-rem").forEach((el) => {
    const end = Number(el.dataset.end || 0);
    if (end > 0) el.textContent = formatMMSS(Math.max(0, end - nowSec));
  });
}, 1000);

function renderRoomColorLegend() {
  const box = $("room-color-legend");
  if (!box) return;
  box.innerHTML = state.members
    .map(
      (m) => `
      <span class="legend-chip">
        <span class="brush-dot-sm" style="background:${esc(m.brush_color || "#F5B759")}"></span>
        <span>${esc(m.nickname)}</span>
      </span>`
    )
    .join("");
}

function spawnDeskBurst(targetUid, text) {
  const card = document.querySelector(`.desk-card[data-uid="${targetUid}"]`);
  if (!card) return;
  const burst = document.createElement("div");
  burst.className = "float-burst";
  burst.textContent = text;
  card.appendChild(burst);
  setTimeout(() => burst.remove(), 1350);
}

// ---- Stage Mode & Mobile Navigation ----
function setStageMode(mode) {
  state.stageMode = mode;
  $("stage-tab-desks").classList.toggle("active", mode === "desks");
  $("stage-tab-pixels").classList.toggle("active", mode === "pixels");
  $("desk-grid").classList.toggle("hidden", mode !== "desks");
  $("pixel-stage").classList.toggle("hidden", mode !== "pixels");
  if (mode === "pixels" && state.pixelBoard) {
    requestAnimationFrame(() => state.pixelBoard.fitToContainer());
  }
}

$("stage-tab-desks").onclick = () => setStageMode("desks");
$("stage-tab-pixels").onclick = () => setStageMode("pixels");

function setMobileView(view) {
  state.mobileView = view;
  document.body.dataset.mobileView = view;
  document.querySelectorAll("[data-mob-nav]").forEach((b) => {
    b.classList.toggle("active", b.dataset.mobNav === view);
  });
  if (view === "desks") setStageMode("desks");
  if (view === "pixels") setStageMode("pixels");
}

document.querySelectorAll("[data-mob-nav]").forEach((btn) => {
  btn.onclick = () => setMobileView(btn.dataset.mobNav);
});
const backToFocus = $("btn-mobile-back-focus");
if (backToFocus) backToFocus.onclick = () => setMobileView("focus");

// ---- Pixel Board UI ----
function updatePixelCountBadge() {
  if (!state.pixelBoard) return;
  $("pixel-count-badge").textContent = `(${state.pixelBoard.pixels.size})`;
}

function updatePixelRuleText(protectMode) {
  const el = $("pixel-rule-copy");
  if (!el) return;
  el.textContent = protectMode
    ? "协作保护模式 · 每人唯一笔色 · 不可覆盖他人作品，橡皮仅可擦自己的格子"
    : "自由覆盖模式 · 每人唯一笔色 · 可覆盖，橡皮仅可擦除自己画的格子";
}

function initPixelBoardUI() {
  const board = new window.PixelBoard($("pixel-canvas"), $("pixel-canvas-wrap"), (x, y, color) => {
    if (!state.user) return $("auth-modal").classList.remove("hidden");
    socket.send({ type: "pixel_place", x, y, color });
  });
  state.pixelBoard = board;

  const setTool = (tool) => {
    board.setTool(tool);
    $("tool-browse").classList.toggle("active", tool === "browse");
    $("tool-brush").classList.toggle("active", tool === "brush");
    $("tool-erase").classList.toggle("active", tool === "erase");
  };

  $("tool-browse").onclick = () => setTool("browse");
  $("tool-brush").onclick = () => setTool("brush");
  $("tool-erase").onclick = () => setTool("erase");
  $("btn-zoom-in").onclick = () => board.setZoom(3);
  $("btn-zoom-out").onclick = () => board.setZoom(-3);
  $("btn-zoom-fit").onclick = () => board.fitToContainer();
  $("btn-toggle-grid").onclick = () => {
    const on = board.toggleGrid();
    $("btn-toggle-grid").classList.toggle("active", on);
  };
  $("btn-export-png").onclick = () => {
    const title = ($("room-title").textContent || "nightdesk").replace(/[^\w\u4e00-\u9fa5-]+/g, "");
    board.exportPNG(title || "nightdesk");
    showToast("📸 高清像素画作已导出！");
  };

  board.onBlockedErase = (existing) => {
    showToast(`🚫 这格是「${existing.nickname}」画的，只能擦除你自己画的像素哦！`);
  };

  board.onHoverChange = (cell, meta, isLongPress) => {
    const el = $("pixel-inspector");
    if (!cell) {
      el.textContent = "浏览模式可拖动缩放 · 长按或悬停查画师";
      return;
    }
    if (meta && meta.nickname) {
      const isMine = state.user && meta.user_id === state.user.id;
      const t = (meta.updated_at || "").slice(5, 16);
      const txt = `(${cell.x}, ${cell.y}) · ${meta.nickname}${isMine ? " (你的)" : ""} · ${t}`;
      el.textContent = txt;
      if (isLongPress) showToast(`🔍 ${txt}`);
    } else {
      el.textContent = `(${cell.x}, ${cell.y}) · 空白像素`;
    }
  };
}

// ---- Danmaku & Chat ----
$("btn-toggle-danmaku").onclick = () => {
  state.danmakuUserPref = !state.danmakuUserPref;
  localStorage.setItem(DANMAKU_PREF_KEY, state.danmakuUserPref ? "1" : "0");
  if (!state.danmakuUserPref) $("danmaku-layer").innerHTML = "";
  syncDanmakuButton();
};

function launchDanmaku(text, color = "#FFFFFF") {
  if (!isDanmakuEffective()) return;
  const layer = $("danmaku-layer");
  const el = document.createElement("div");
  el.className = "danmaku-item";
  el.style.color = color;
  const topPct = 6 + (state.danmakuLane % 6) * 14;
  state.danmakuLane += 1;
  el.style.top = `${topPct}%`;
  const duration = 9 + Math.random() * 4;
  el.style.animationDuration = `${duration}s`;
  el.textContent = text;
  layer.appendChild(el);
  setTimeout(() => el.remove(), (duration + 0.5) * 1000);
}

const moderationHandlers = {
  onBlock: async (targetUid, nickname) => {
    if (!confirm(`屏蔽「${nickname}」后，你将不再看到 TA 的聊天和弹幕，确定吗？`)) return;
    try {
      const res = await apiRequest(`/api/blocks/${targetUid}`, { method: "POST" });
      state.blockedIds = new Set(res.blocked_ids || []);
      renderAllMessages();
      showToast(`🚫 已屏蔽 ${nickname}`);
    } catch (err) {
      showToast(err.message);
    }
  },
  onMute: async (targetUid, nickname) => {
    if (!confirm(`确定在本房间禁言「${nickname}」10 分钟吗？`)) return;
    try {
      await apiRequest(`/api/rooms/${encodeURIComponent(state.currentRoomId)}/mute`, {
        method: "POST",
        body: JSON.stringify({ user_id: targetUid, minutes: 10 }),
      });
      showToast(`🔇 已禁言 ${nickname} 10 分钟`);
    } catch (err) {
      showToast(err.message);
    }
  },
  onDeleteMsg: async (msgId) => {
    try {
      await apiRequest(`/api/admin/messages/${msgId}`, { method: "DELETE" });
    } catch (err) {
      showToast(err.message);
    }
  },
};

function renderAllMessages() {
  const box = $("chat-list");
  box.innerHTML = "";
  state.messages.forEach((m) => appendMessage(m, false));
  box.scrollTop = box.scrollHeight;
}

function appendMessage(m, scroll = true) {
  const box = $("chat-list");
  const el = renderChatMessageEl(m, state.user, state.currentRoomMeta, state.blockedIds, moderationHandlers);
  if (!el) return;
  box.appendChild(el);
  if (scroll) box.scrollTop = box.scrollHeight;
}

$("danmaku-colors").querySelectorAll(".color-dot").forEach((dot) => {
  dot.onclick = () => {
    $("danmaku-colors").querySelectorAll(".color-dot").forEach((d) => d.classList.remove("active"));
    dot.classList.add("active");
    state.danmakuColor = dot.dataset.color;
  };
});

function sendChat() {
  const input = $("chat-input");
  const content = input.value.trim();
  if (!content) return;
  if (!state.user) return $("auth-modal").classList.remove("hidden");
  socket.send({
    type: "chat",
    content,
    is_danmaku: $("chk-send-danmaku").checked,
    color: state.danmakuColor,
  });
  input.value = "";
}
$("btn-send-chat").onclick = sendChat;
$("chat-input").addEventListener("keydown", (e) => {
  if (e.key === "Enter") sendChat();
});

// ---- Pomodoro Buttons ----
$("timer-presets").querySelectorAll("[data-min]").forEach((chip) => {
  chip.onclick = () => {
    if (!timer.selectPreset(Number(chip.dataset.min), chip.dataset.mode)) return;
    $("timer-presets").querySelectorAll("[data-min]").forEach((c) => c.classList.remove("active"));
    chip.classList.add("active");
  };
});

const morePresetsBtn = $("btn-more-presets");
if (morePresetsBtn) {
  morePresetsBtn.onclick = () => {
    $("extra-presets-row").classList.toggle("hidden");
  };
}

$("btn-timer-start").onclick = async () => {
  if (!state.user) return $("auth-modal").classList.remove("hidden");
  try {
    await timer.start(state.currentRoomId, $("task-input").value.trim());
  } catch (err) {
    showToast(err.message || "开始专注失败");
  }
};
$("btn-timer-stop").onclick = () => timer.cancel();

// ---- Audio Controls: Local Mute vs Room DJ Controls ----
function syncLocalAudioUI() {
  const muted = window.cyberAudio.localMuted;
  const playing = state.music && state.music.is_playing && !muted;
  $("btn-local-mute").textContent = muted ? "🔇 本机已静音 · 点此开启声音" : "🔊 本机听歌中 · 点此静音";
  $("btn-local-mute").classList.toggle("btn-amber", muted);
  $("btn-local-mute").classList.toggle("btn-mint", !muted);
  $("eq-bars").classList.toggle("paused", !playing);
  if (state.music) {
    $("music-banner-text").textContent = muted
      ? `本机静音 · ${state.music.track_title}`
      : `${state.music.is_playing ? "同步播放" : "全房已暂停"}：${state.music.track_title}`;
  }
}

$("btn-local-mute").onclick = () => {
  const unmuted = window.cyberAudio.toggleLocalMute();
  syncLocalAudioUI();
  showToast(unmuted ? "🎧 已开启本机同步音乐（不影响他人）" : "🔇 本机已静音（室友不受影响）");
};
$("music-banner").onclick = () => $("btn-local-mute").click();

const expandMixerBtn = $("btn-toggle-mixer");
if (expandMixerBtn) {
  expandMixerBtn.onclick = () => {
    $("mixer-drawer").classList.toggle("hidden");
  };
}

$("btn-room-music-play").onclick = () => {
  socket.send({ type: "music_control", cmd: "toggle_play" });
};
$("btn-room-music-next").onclick = () => {
  socket.send({ type: "music_control", cmd: "next_track" });
};
$("btn-play-url").onclick = () => {
  const url = $("custom-audio-url").value.trim();
  const title = $("custom-audio-title").value.trim();
  if (!url.startsWith("https://")) {
    showToast("远程点歌仅支持安全的 https:// 音频直链");
    return;
  }
  window.cyberAudio.setAllowRemoteAudio(true);
  if ($("chk-allow-remote-audio")) $("chk-allow-remote-audio").checked = true;
  socket.send({ type: "music_control", cmd: "play_url", audio_url: url, title: title || "同学点歌" });
  $("custom-audio-url").value = "";
  $("custom-audio-title").value = "";
};

if ($("chk-allow-remote-audio")) {
  $("chk-allow-remote-audio").onchange = (e) => {
    window.cyberAudio.setAllowRemoteAudio(e.target.checked);
  };
}
window.cyberAudio.onRemoteError = (msg) => showToast(`🎵 ${msg}`);

$("vol-music").oninput = (e) => window.cyberAudio.setMusicVolume(e.target.value);
$("vol-rain").oninput = (e) => window.cyberAudio.setAmbient("rain", e.target.value);
$("vol-fire").oninput = (e) => window.cyberAudio.setAmbient("fire", e.target.value);
$("vol-wave").oninput = (e) => window.cyberAudio.setAmbient("wave", e.target.value);

function renderPresetTracks() {
  const box = $("preset-tracks");
  box.innerHTML = state.presets
    .map((p) => {
      const active = state.music && state.music.mode === "synth" && state.music.track_id === p.id ? "active" : "";
      return `
        <button class="track-btn ${active}" data-track="${esc(p.id)}">
          <div style="font-size:12px;font-weight:600;">${esc(p.title)}</div>
          <small>${esc(p.mood)} · ${p.bpm} BPM</small>
        </button>`;
    })
    .join("");
  box.querySelectorAll("[data-track]").forEach((btn) => {
    btn.onclick = () => socket.send({ type: "music_control", cmd: "select_preset", track_id: btn.dataset.track });
  });
}

function updateMusicUI(music, serverTime) {
  if (!music) return;
  window.cyberAudio.syncState(music, serverTime);
  syncLocalAudioUI();
  renderPresetTracks();
}

// ---- Sidebar Tabs, Leaderboard & My Footprint ----
function activateSidebarTab(tab) {
  document.querySelectorAll(".tab-btn").forEach((b) => b.classList.toggle("active", b.dataset.tab === tab));
  $("pane-chat").classList.toggle("hidden", tab !== "chat");
  $("pane-rank").classList.toggle("hidden", tab !== "rank");
  $("pane-me").classList.toggle("hidden", tab !== "me");
  if (tab === "me") loadMyStats();
}

document.querySelectorAll(".tab-btn").forEach((btn) => {
  btn.onclick = () => activateSidebarTab(btn.dataset.tab);
});

function setLbMode(mode) {
  state.lbMode = mode;
  $("btn-lb-today").classList.toggle("active", mode === "today");
  $("btn-lb-all").classList.toggle("active", mode === "all_time");
  $("btn-lb-artists").classList.toggle("active", mode === "artists");
  renderLeaderboard();
}
$("btn-lb-today").onclick = () => setLbMode("today");
$("btn-lb-all").onclick = () => setLbMode("all_time");
$("btn-lb-artists").onclick = async () => {
  setLbMode("artists");
  try {
    state.leaderboard = await apiRequest("/api/leaderboard");
    renderLeaderboard();
  } catch (_) {}
};

function renderLeaderboard() {
  const list = state.leaderboard[state.lbMode] || [];
  const box = $("lb-list");
  if (!list.length) {
    const emptyMsg =
      state.lbMode === "artists"
        ? "还没有像素大触上榜，快去像素共创墙画下第一笔！🎨"
        : "还没有人完成番茄打卡呢，快抢占今日榜首！🔥";
    box.innerHTML = `<div style="text-align:center;color:var(--text-muted);padding:32px 12px;font-size:13px;">${emptyMsg}</div>`;
    return;
  }
  const medals = ["🥇", "🥈", "🥉"];
  box.innerHTML = list
    .map((item, idx) => {
      const metric = state.lbMode === "artists" ? `${item.pixels} 像素` : `${item.minutes} 分钟`;
      return `
        <div class="lb-row">
          <div class="lb-rank">${medals[idx] || idx + 1}</div>
          ${window.renderAvatar(item.avatar, "sm")}
          <div class="lb-info">
            <div style="font-size:13px;font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">${esc(item.nickname)}</div>
            <div style="font-size:11px;color:var(--text-muted);">Lv.${item.level_info.level} ${esc(item.level_info.title)} · ☕ ${item.coffees}</div>
          </div>
          <div class="lb-min">${metric}</div>
        </div>`;
    })
    .join("");
}

async function loadMyStats() {
  const box = $("me-pane-content");
  if (!state.user) {
    box.innerHTML = `<div style="text-align:center;color:var(--text-muted);padding:24px;">登录后查看你的专属专注足迹</div>`;
    return;
  }
  try {
    const data = await apiRequest("/api/me");
    state.user = data.user;
    state.blockedIds = new Set(data.blocked_ids || []);
    updateUserChip();
    const u = data.user;
    const lv = u.level_info;
    const pct =
      lv.next_min > lv.floor_min
        ? Math.min(100, Math.round(((lv.current_min - lv.floor_min) / (lv.next_min - lv.floor_min)) * 100))
        : 100;

    const logsHtml = (data.recent_logs || []).length
      ? data.recent_logs
          .map(
            (l) => `
            <div class="lb-row" style="justify-content:space-between;">
              <div style="min-width:0;">
                <div style="font-size:13px;font-weight:600;">🍅 ${esc(l.task)}</div>
                <div style="font-size:11px;color:var(--text-muted);">${esc(l.room_name || "")} · ${esc(l.completed_at)}</div>
              </div>
              <div class="lb-min">+${l.minutes}m</div>
            </div>`
          )
          .join("")
      : `<div style="font-size:12px;color:var(--text-muted);text-align:center;padding:16px;">完成第一次番茄打卡后，这里会记录你的足迹！</div>`;

    box.innerHTML = `
      <div class="lb-row" style="padding:12px;">
        ${window.renderAvatar(u.avatar, "lg")}
        <div style="flex:1;min-width:0;">
          <div style="font-size:16px;font-weight:700;">${esc(u.nickname)}</div>
          <div style="font-size:12px;color:var(--accent-amber);margin-top:2px;">Lv.${lv.level} · ${esc(lv.title)}</div>
          <div class="progress-track"><div class="progress-fill" style="width:${pct}%"></div></div>
          <div style="font-size:10px;color:var(--text-muted);margin-top:4px;">下一等级：${esc(lv.next_title)} (${lv.current_min}/${lv.next_min}分钟)</div>
        </div>
      </div>
      <div class="stat-grid">
        <div class="stat-box"><div class="stat-val">${u.today_focus_minutes}m</div><div class="stat-lbl">今日专注</div></div>
        <div class="stat-box"><div class="stat-val">${u.total_focus_minutes}m</div><div class="stat-lbl">累计专注</div></div>
        <div class="stat-box"><div class="stat-val">⚡ ${u.paint_charges ?? 0}</div><div class="stat-lbl">无冷却颜料</div></div>
        <div class="stat-box"><div class="stat-val">🎨 ${u.pixels_placed ?? 0}</div><div class="stat-lbl">共创像素格</div></div>
        <div class="stat-box"><div class="stat-val">👍 ${u.likes_received}</div><div class="stat-lbl">收获加油</div></div>
        <div class="stat-box"><div class="stat-val">☕ ${u.coffees_received}</div><div class="stat-lbl">收到咖啡</div></div>
      </div>
      <div style="font-size:13px;font-weight:700;margin-top:6px;">📝 最近打卡记录</div>
      ${logsHtml}`;
  } catch (_) {}
}

// ---- Boot ----
async function boot() {
  initPixelBoardUI();
  renderAvatarPicker("register-avatar-picker", state.regAvatar, (k) => (state.regAvatar = k));
  syncDanmakuButton();
  setMobileView("focus");
  timer._emitRender();

  await loadRooms();
  try {
    const data = await apiRequest("/api/me");
    state.user = data.user;
    state.blockedIds = new Set(data.blocked_ids || []);
    updateUserChip();
    $("auth-modal").classList.add("hidden");
    if (data.focus) timer.restoreFromServer(data.focus);
    await attemptEnterRoom(state.currentRoomId);
    loadMyStats();
    return;
  } catch (_) {
    // Not logged in yet
  }
  $("auth-modal").classList.remove("hidden");
}

boot();
