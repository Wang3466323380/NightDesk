# 🌙 夜航自习室 · NightDesk

> **轻量级多人实时赛博自习室 · 同步 Lo-Fi 听歌 · 弹幕互动 · 像素共创画墙**

一个无需重量级前端框架、单机仅占 ~20 MB 内存的趣味多人联机自习与摸鱼空间。邀请室友和朋友注册账号、挑选可爱的虚拟形象坐进同一间房，一起开番茄钟专注打卡、听同步 Lo-Fi 轻音乐、发全屏弹幕，还能用「专注赢来的颜料」在专属像素画墙上实时共创涂鸦！

---

## ✨ 核心特色

### 1. 🪑 可视化多人自习室 & 动态工位
* **独立账号体系**：支持注册/登录（`scrypt` 加盐密码哈希 + Token 会话持久化），内置 **12 款原创 SVG 萌系虚拟形象**（耳机猫猫、佛系水豚、熬夜鸮神、学霸柴犬、通宵小幽灵等），支持自定义昵称和个性签名。
* **动态无限工位**：不限制房间人数，工位区始终呈现「所有在线成员 + 末尾 1 个邀请好友空位」，简洁不杂乱。
* **多主题房间 & 权限管理**：
  * 内置 3 间默认主题房（🌙 深夜卷王房 / ☕ 摸鱼听歌房 / 📚 期末急救室），支持用户自由新建主题房；
  * 支持设置 **🔒 房间密码** 和 **👁️ 隐藏房间**（不在大厅列表显示，仅凭邀请链接进入）；
  * 一键生成**房间直达邀请链接**并复制到剪贴板；
  * 首个注册账号自动成为管理员，独享 **🛡️ 房主后台**（查看全站含隐藏房间在内的所有房间与用户）。

### 2. 🍅 番茄钟打卡 & 实时卷王榜
* 支持 1 分钟体验 / 25 / 45 / 60 分钟专注及 5 分钟休息，开始后实时同步你的任务与倒计时到全房工位。
* 本项目不设置“切后台即打断专注”的强硬限制，专注全凭大家自觉。
* 打卡完成后自动记录到 SQLite，累计升级趣味称号（`Lv.1 刚坐下` → `Lv.6 学术传奇`），全房飘过庆祝弹幕，实时更新 **🔥 今日卷王榜** 与 **👑 历史总榜**。
* 支持点击好友工位互相 **👍 点赞加油** 或 **☕ 递咖啡**，触发实时粒子动效。

### 3. 🎨 像素共创画墙（r/place 风格 × 专注联动）
* 每间自习室自带一块 **`64 × 40`** 实时同步像素画布，所有绘制持久保存至 SQLite，支持一键导出高清 PNG 作品图。
* **每人专属唯一笔色**：每位用户自动分配互不重复的高对比度专属颜色，工位与画板图例清晰标注。
* **严格归属保护**：橡皮擦仅可擦除自己绘制的像素（前后端双重校验）。
* **专注 ↔ 涂鸦联动**：新用户自带 30 滴无冷却颜料，**每完成 1 分钟番茄钟专注奖励 `+10` 滴颜料（单轮上限 `200` 滴）**；无颜料时每 2 秒也可免费点 1 格。
* **默认规则**：默认自由覆盖模式（可覆盖他人像素，但橡皮仅可擦除自己画的格子）；新建房间时可选开启 **🛡️ 协作保护模式**（禁止覆盖他人作品）。

### 4. 🎧 全房同步 Lo-Fi 音乐 & 个人白噪音混音
* **零外链离线 Lo-Fi 合成引擎**：基于 Web Audio API 实时合成 4 套风格迥异的电钢/爵士/星空/赛博缓拍音乐频道，永不失效且全房间进度同步；同时也支持粘贴直链 MP3 URL 全房点歌。
* **个人白噪音混音台**：独立音量滑块自由叠加 🌧️ 窗外雨声 / 🔥 温暖壁炉 / 🌊 轻柔海浪。

### 5. 💬 全屏飘过弹幕 & 实时聊天室
* 支持 6 种弹幕颜色发射到主舞台上方丝滑飘过，支持一键静音/关闭屏幕弹幕，兼顾沉浸专注与课间摸鱼。

---

## 🛠️ 技术栈与项目结构

* **后端**：Python 3.10+ · FastAPI · Uvicorn · WebSockets · SQLite (WAL)
* **前端**：原生 HTML5 / CSS3 / ES6 JavaScript · HTML5 Canvas · Web Audio API（零构建依赖，开箱即用）

```text
cyber-study/
├── server.py              # FastAPI 后端、REST 接口、WebSocket 实时房间与 SQLite 持久化
├── requirements.txt       # Python 依赖清单
├── static/
│   ├── index.html         # 主页面结构与弹窗
│   ├── styles.css         # 星空毛玻璃深色主题与响应式布局
│   ├── app.js             # 状态管理、WebSocket 同步、番茄钟、弹幕、邀请与管理后台
│   ├── pixelboard.js      # 64×40 实时像素共创画板引擎与 PNG 导出
│   ├── audio.js           # Web Audio API Lo-Fi 音乐合成器与白噪音混音台
│   └── avatars.js         # 12 款原创 SVG 虚拟形象
├── .gitignore
├── LICENSE
└── README.md
```

---

## 🚀 快速启动

### 1. 本地运行

```bash
git clone https://github.com/Wang3466323380/NightDesk.git
cd NightDesk

python -m venv venv
# Windows:
venv\Scripts\activate
# Linux / macOS:
# source venv/bin/activate

pip install -r requirements.txt
uvicorn server:app --host 0.0.0.0 --port 8080
```

浏览器打开 `http://127.0.0.1:8080` 即可使用（首次启动会自动初始化 `study.db` 数据库，**第一个注册的账号将自动拥有管理员权限**）。

### 2. Linux 云服务器后台常驻部署（systemd）

创建 `/etc/systemd/system/cyber-study.service`：

```ini
[Unit]
Description=NightDesk Cyber Study Room
After=network.target

[Service]
Type=simple
User=ubuntu
WorkingDirectory=/home/ubuntu/cyber-study
ExecStart=/home/ubuntu/cyber-study/venv/bin/uvicorn server:app --host 0.0.0.0 --port 8080
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
```

启用并启动服务：

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now cyber-study
sudo systemctl status cyber-study
```

别忘了在云服务器安全组/防火墙中放行 TCP `8080` 端口。

---

## 📌 版本记录

* **`v1.1.0` · 今晚一起亮灯**：
  * **🏢 宿舍亮灯计划**：每间房新增像素宿舍楼，每天不同成员完成 ≥25 分钟正式专注点亮 1 扇窗，2 人解锁楼下小猫，4 人解锁星空夜景，保留昨日亮灯记录
  * **📱 手机首屏与沉浸模式重构**：360×640 / 390×844 首屏免滚动直接开始专注；本机静音与全房电台分离；专注期间自动静默弹幕与礼物，结束后统一汇总提醒
  * **🎨 像素画板触控体验升级**：默认浏览平移模式防误触、双指缩放、双击复位、长按查画师，支持协作保护模式与原子化不重复扣费事务
  * **🔄 专注轮次持久化与断网找回**：新增 `focus_runs` 服务端轮次表与幂等结算，锁屏/断网恢复后自动补交且只结算一次，WebSocket 改为指数退避重连 + 短期连接票据
  * **🛡️ 限流防护、安全会话与自动化备份**：注册/登录退避、scrypt 并发限流、站长邀请码、聊天/弹幕/互动/画板独立限流、个人屏蔽与房主禁言、HttpOnly Cookie + CSRF 校验、客户端安全加固与官方 SQLite 一致性备份脚本（含 6 项模拟时钟回归测试）
* **`v1.0.0`**：首个完备正式版（Web + 安卓 APK + Windows EXE + PWA）
  * 完整账号注册登录、12 款 SVG 虚拟形象与个人足迹
  * 多主题房间、密码房、隐藏房、一键邀请链接、应用内 **「🚪 链接进房」** 直达与站长后台
  * 动态无限工位、番茄钟打卡、今日/总榜/像素大触排行榜
  * Web Audio API 全房同步 Lo-Fi 音乐合成器与白噪音混音
  * 全屏彩色弹幕、聊天室与工位点赞/递咖啡互动
  * `64×40` 实时像素共创画墙（每人专属唯一画笔色、仅限擦除本人像素、专注赚颜料与 PNG 导出）
  * 提供 **📱 原生安卓客户端（`.apk`）** 与 **💻 Windows 桌面端（`.exe`）** 一键下载（见 [Releases](https://github.com/Wang3466323380/NightDesk/releases)）

---

## 📄 License

本项目基于 [MIT License](LICENSE) 开源。
