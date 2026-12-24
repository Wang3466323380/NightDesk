// UI Renderers: Dormitory Building Lights SVG, Desks, Chat (with moderation), Leaderboard, Footprint, Toasts

export function esc(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

export function showToast(msg) {
  const box = document.getElementById("toast-container");
  if (!box) return;
  const el = document.createElement("div");
  el.className = "toast";
  el.textContent = msg;
  box.appendChild(el);
  setTimeout(() => el.remove(), 3400);
}

export async function copyToClipboard(text) {
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch (_) {}
  try {
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.style.position = "fixed";
    ta.style.left = "-9999px";
    document.body.appendChild(ta);
    ta.focus();
    ta.select();
    const ok = document.execCommand("copy");
    ta.remove();
    return ok;
  } catch (_) {
    return false;
  }
}

export function renderDormLights(containerEl, lights) {
  if (!containerEl || !lights) return;
  const lit = Number(lights.lit_count || 0);
  const target = Number(lights.target || 4);
  const yday = Number(lights.yesterday_lit_count || 0);
  const unlockedCat = Boolean(lights.unlocked_cat || lit >= 2);
  const unlockedStars = Boolean(lights.unlocked_stars || lit >= target);
  const remain = Math.max(0, target - lit);

  const contributors = lights.contributors || [];
  const winColor = (idx) => {
    if (idx < lit) {
      return contributors[idx]?.brush_color || "#FFD58A";
    }
    return "#1c2541";
  };

  let statusLine = "";
  if (lit === 0) {
    statusLine = `今晚还没亮灯 · 完成 25 分钟正式专注点亮第 1 扇窗`;
  } else if (unlockedStars) {
    statusLine = `✨ 今晚已有 ${lit} 位同学亮灯 · 已解锁星空夜景！`;
  } else if (unlockedCat) {
    statusLine = `🐱 今晚已有 ${lit}/${target} 位同学亮灯 · 楼下小猫来了，再差 ${remain} 人解锁星空`;
  } else {
    statusLine = `💡 今晚已有 ${lit}/${target} 位同学亮灯 · 再来 1 人召唤楼下小猫`;
  }

  const contribHtml = contributors.length
    ? contributors
        .slice(0, 6)
        .map(
          (c) =>
            `<span class="dorm-chip" title="${esc(c.nickname)} 今日已亮灯"><span class="brush-dot-sm" style="background:${esc(
              c.brush_color
            )}"></span>${esc(c.nickname)}</span>`
        )
        .join("")
    : "";

  const starsSvg = unlockedStars
    ? `
      <g class="dorm-stars">
        <circle cx="14" cy="11" r="1.5" fill="#FFD58A"/>
        <circle cx="30" cy="7" r="1.2" fill="#E0E7FF"/>
        <circle cx="76" cy="9" r="1.6" fill="#8DE8C5"/>
        <circle cx="94" cy="15" r="1.2" fill="#FFD58A"/>
        <circle cx="106" cy="8" r="1.5" fill="#B6A1FF"/>
        <path class="shooting-star" d="M84 6 L98 13" stroke="#FFD58A" stroke-width="1.3" stroke-linecap="round"/>
      </g>`
    : `<circle cx="96" cy="11" r="4" fill="#FFD58A" opacity="0.85"/><circle cx="98" cy="9.5" r="3.4" fill="#131930"/>`;

  const catSvg = unlockedCat
    ? `
      <g transform="translate(88, 41)" title="亮灯小猫">
        <rect x="2" y="4" width="10" height="7" rx="2" fill="#FFD58A"/>
        <polygon points="3,4 4,0 6,4" fill="#FFD58A"/>
        <polygon points="9,4 11,0 11,4" fill="#FFD58A"/>
        <rect x="4" y="6" width="1.5" height="1.5" fill="#101425"/>
        <rect x="8" y="6" width="1.5" height="1.5" fill="#101425"/>
        <path d="M12 9 Q16 7 15 4" stroke="#FFD58A" stroke-width="1.6" fill="none" stroke-linecap="round"/>
      </g>`
    : "";

  containerEl.classList.toggle("stars-unlocked", unlockedStars);
  containerEl.innerHTML = `
    <div class="dorm-svg-wrap">
      <svg viewBox="0 0 118 56" width="118" height="56" xmlns="http://www.w3.org/2000/svg" aria-label="宿舍亮灯进度">
        <rect x="0" y="0" width="118" height="56" rx="10" fill="#131930"/>
        ${starsSvg}
        <rect x="20" y="16" width="60" height="36" rx="3" fill="#252E49" stroke="#39466E" stroke-width="1.2"/>
        <rect x="16" y="13" width="68" height="4" rx="2" fill="#334166"/>
        <rect x="28" y="22" width="16" height="10" rx="2" fill="${winColor(0)}" ${0 < lit ? 'stroke="#FFF8DC" stroke-width="1"' : ""}/>
        <rect x="54" y="22" width="16" height="10" rx="2" fill="${winColor(1)}" ${1 < lit ? 'stroke="#FFF8DC" stroke-width="1"' : ""}/>
        <rect x="28" y="37" width="16" height="10" rx="2" fill="${winColor(2)}" ${2 < lit ? 'stroke="#FFF8DC" stroke-width="1"' : ""}/>
        <rect x="54" y="37" width="16" height="10" rx="2" fill="${winColor(3)}" ${3 < lit ? 'stroke="#FFF8DC" stroke-width="1"' : ""}/>
        ${catSvg}
        <rect x="0" y="51" width="118" height="5" fill="#1B2238"/>
      </svg>
    </div>
    <div class="dorm-text-col">
      <div class="dorm-title-row">
        <strong>🏢 宿舍亮灯计划</strong>
        <span class="dorm-count-badge">${lit}/${target}</span>
        <span class="dorm-yday">昨日亮灯 ${yday} 扇</span>
      </div>
      <div class="dorm-desc">${esc(statusLine)}</div>
      ${contribHtml ? `<div class="dorm-chips">${contribHtml}</div>` : ""}
    </div>
  `;
}

export function renderChatMessageEl(m, currentUser, currentRoomMeta, blockedSet, handlers) {
  if (m.user_id && blockedSet.has(m.user_id) && m.msg_type !== "system") {
    return null;
  }
  const div = document.createElement("div");
  div.dataset.msgId = String(m.id || "");
  if (m.msg_type === "system") {
    div.className = "chat-msg system";
    div.textContent = m.content;
    return div;
  }

  div.className = "chat-msg";
  const timeShort = (m.created_at || "").slice(11, 16);
  const avatarWrap = document.createElement("div");
  avatarWrap.innerHTML = window.renderAvatar(m.avatar, "sm");

  const bubble = document.createElement("div");
  bubble.className = "chat-bubble";

  const meta = document.createElement("div");
  meta.className = "chat-meta";

  const nameSpan = document.createElement("span");
  const strong = document.createElement("strong");
  strong.textContent = m.nickname || "同学";
  nameSpan.appendChild(strong);
  if (m.msg_type === "danmaku") {
    const b = document.createElement("span");
    b.className = "danmaku-badge";
    b.textContent = "弹幕";
    nameSpan.appendChild(document.createTextNode(" "));
    nameSpan.appendChild(b);
  }

  const rightMeta = document.createElement("span");
  rightMeta.style.display = "inline-flex";
  rightMeta.style.alignItems = "center";
  rightMeta.style.gap = "6px";
  const timeEl = document.createElement("span");
  timeEl.textContent = timeShort;
  rightMeta.appendChild(timeEl);

  // Moderation buttons (Block / Mute / Admin Delete)
  const isSelf = currentUser && m.user_id === currentUser.id;
  const isRoomOwner = currentUser && currentRoomMeta && currentRoomMeta.created_by === currentUser.id;
  const isAdmin = currentUser && currentUser.is_admin;

  if (currentUser && m.user_id && !isSelf) {
    const blkBtn = document.createElement("button");
    blkBtn.className = "msg-act-btn";
    blkBtn.title = "仅自己屏蔽该成员发言";
    blkBtn.textContent = "屏蔽";
    blkBtn.onclick = () => handlers.onBlock(m.user_id, m.nickname);
    rightMeta.appendChild(blkBtn);

    if (isRoomOwner || isAdmin) {
      const muteBtn = document.createElement("button");
      muteBtn.className = "msg-act-btn";
      muteBtn.title = "在本房间禁言 10 分钟";
      muteBtn.textContent = "禁言";
      muteBtn.onclick = () => handlers.onMute(m.user_id, m.nickname);
      rightMeta.appendChild(muteBtn);
    }
  }
  if (isAdmin && m.id) {
    const delBtn = document.createElement("button");
    delBtn.className = "msg-act-btn danger";
    delBtn.title = "管理员删除消息";
    delBtn.textContent = "删";
    delBtn.onclick = () => handlers.onDeleteMsg(m.id);
    rightMeta.appendChild(delBtn);
  }

  meta.appendChild(nameSpan);
  meta.appendChild(rightMeta);

  const textDiv = document.createElement("div");
  textDiv.className = "chat-text";
  textDiv.style.color = m.msg_type === "danmaku" ? m.color : "#EEF2FF";
  textDiv.textContent = m.content; // Strict textContent rendering

  bubble.appendChild(meta);
  bubble.appendChild(textDiv);
  div.appendChild(avatarWrap.firstElementChild);
  div.appendChild(bubble);
  return div;
}
