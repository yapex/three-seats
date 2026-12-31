# ThreeSeats 系统架构与交付方案（ARCHITECTURE v1.0）

- **更新日期**：2026-12-30
- **开源协议**：MIT License（零私人域名/路径硬编码；外部 AI 通道与消息通知均采用 `.env` 可插拔适配器）
- **配套文档**：[PRD.md](./PRD.md)

---

## 1. 4 设备部署与网络拓扑

```mermaid
flowchart LR
    subgraph LAN["家庭局域网 Wi-Fi"]
        T1["平板 A（孩子 1）\nPWA 全屏 / 私人底牌 + 专属教练"]
        T2["平板 B（孩子 2）\nPWA 全屏 / 私人底牌 + 专属教练"]
    end

    subgraph Tailnet["Tailscale Tailnet + 飞书远程管理"]
        MBA["MacBook Air（家长端）\n家长座位 + 幕后小抄 + 战局影院大屏"]
        FS["飞书（家长手机/电脑）\n审批申请 / 接收 3 行小抄 / 自然语言加时"]
    end

    subgraph Mini["Mac mini 常驻服务器"]
        SRV["ThreeSeats Backend (Python FastAPI)\n0.0.0.0:3890 (HTTP + WS)\n家庭账户 Cookie + 防沉迷闸门"]
        TS["tailscale serve\nHTTPS :8890 -> 127.0.0.1:3890"]
        DB[("SQLite\nHandEventLog 单真源")]
        ENG["PokerEngine Adapter\n基于 uoftcprg/pokerkit (TDA/PHH/Equity)"]
        GD["GeminiDock Daemon\n127.0.0.1:8790\nlane: threeseats_coach (Ultra)"]
        PI["pi --mode rpc --no-tools\n常驻快模型热路径 + 深度兜底"]
        FB["LocalRuleFallback\n本地确定性句库与复盘模板"]
        HRM["Hermes Gateway + threeseats-admin CLI\n仅本机 127.0.0.1 可调"]
    end

    T1 <-->|"HTTP / WS :3890"| SRV
    T2 <-->|"HTTP / WS :3890"| SRV
    MBA <-->|"HTTPS / WSS :8890"| TS
    TS <--> SRV
    SRV <--> ENG
    SRV <--> DB
    SRV -->|"深度教练（串行队列，NO_PROXY）"| GD
    SRV -->|"热路径 ≤1.5s / 深度兜底"| PI
    SRV -->|"超时熔断 0ms 兜底"| FB
    SRV -->|"申请/小抄推送 (hermes send)"| HRM
    HRM <-->|"双向飞书审批与查询"| FS
    HRM -->|"本机 CLI 授权与改配额"| DB
```

### 1.1 端口分配与局域网/Tailscale 部署规范
- **可配置端口（默认 `3890`）**：
  - 本机监听：`0.0.0.0:${THREESEATS_PORT:-3890}`（供局域网平板访问 `http://<server-lan-ip>:3890`）；
  - 可选 Tailscale HTTPS 映射（使用独立空闲端口，避免覆盖已有 `tailscale serve` 规则，且**严禁开启 Funnel 暴露公网**）：
    ```bash
    tailscale serve --bg --https=8890 http://127.0.0.1:3890
    # 家长端访问 https://<your-tailscale-host>.ts.net:8890
    ```
- **macOS 防火墙避坑硬门禁**：
  - 仅监听 `0.0.0.0:3890` 且在本机用 `localhost` / `.local` 测通 **不算通过**（本机 mDNS 会走 `::1` / `127.0.0.1`，绕过应用防火墙）。
  - 必须显式在 macOS 应用防火墙放行 Python/uvicorn 进程，并从**外部平板实机**打开页面 + 建立 WebSocket 才算连通验收通过。
- **本机代理避坑**：服务端调用本机回环 HTTP 适配器（如 `http://127.0.0.1:8790`）时，HTTP 客户端必须显式绕过系统代理（`trust_env=False` / `NO_PROXY='*'`），防止本地回环请求被代理拦截。

---

## 2. 技术栈选型与目录设计

基于 ThreeSeats 核心需求的第一性原理选型：**后端 Python（FastAPI + WebSocket + `pokerkit` + SQLite + `uv`）+ 前端 React + TypeScript + Vite + Tailwind + PWA**。
- **核心选型依据**：直接复用开源顶配引擎 **`uoftcprg/pokerkit`（MIT）**，一次性解决 TDA 边界结算（多层边池、不足额 All-in、奇数筹码）、PHH 国际标准手牌日志与高速牌型评估，省掉从零手写 1,500 行高危数学内核；同时 FastAPI + Pydantic v2 原生适配 WebSocket、LLM 输出 Schema 强校验、异步子进程托管 `pi --mode rpc` 与本机 `GeminiDock` 直连。

```text
three-seats/
├── PRD.md
├── ARCHITECTURE.md
├── pyproject.toml              # uv 管理的 Python 后端与引擎依赖（pokerkit, fastapi, uvicorn, pydantic, httpx, pytest）
├── backend/
│   ├── threeseats/
│   │   ├── engine/             # 基于 pokerkit 的确定性状态机封装、PRNG、胜率算子、PHH/分叉重演、TDA 边界适配
│   │   ├── roster/             # 雇佣制角色卡（教练/陪练 Persona、Bot 策略表、特训模板、本地句库）+ glossary.json
│   │   ├── coach/              # CoachProvider 双轨路由（GeminiDock 串行队列 + pi rpc 热路径 + Output Guard）
│   │   ├── db/                 # SQLite 单真源存储、家庭账户 Cookie/PIN、防沉迷闸门与 PlayerCoachContext 聚合
│   │   ├── server/             # FastAPI + WebSocket 房间同步、底牌视图裁剪、断线自愈、Hermes 推送桥
│   │   └── admin_cli.py        # 仅本机可调的 threeseats-admin CLI（供 Hermes + 飞书远程审批与查询）
│   └── tests/                  # ≥30 组 TDA Golden Cases、10,000 手筹码守恒压测、账户隔离与防沉迷防绕过测试
├── frontend/                   # React + TypeScript + Vite + Tailwind + PWA（孩子平板端 / 家长端 / 战局影院 / 招募馆）
└── data/                       # 运行时数据目录（gitignored）：threeseats.sqlite + 导出备份
```

---

## 3. 核心模块架构设计

### 3.1 确定性扑克引擎封装（`backend/threeseats/engine`）
- **复用 `uoftcprg/pokerkit` 内核**：不重复发明边池与牌型评估，围绕 `pokerkit.NoLimitTexasHoldem` 封装确定性门面 `HandEngine`：
  - **可复现发牌**：使用 `random.Random(seed)` 生成固定 52 张牌序传入 `pokerkit` 发牌，每手落盘 `seed`；
  - **筹码守恒硬断言**：每次动作推进后强制断言 `sum(stacks) + sum(pots) + sum(bets) == initial_table_chips`；
  - **TDA 2024 边界验证**：通过自建 `≥30` 组 Golden Cases 覆盖多层边池、不足额 All-in 不重开加注、奇数筹码按 BTN 后首位分配、盲注不够自动 All-in、多人平分、单挑（Heads-up）特殊盲注位规则；
  - **确定性胜率与概率教学算子（`equity.py`）**：翻前/翻牌圈用固定子种子蒙特卡洛（`N = 2000`）调用 `pokerkit.StandardHighHand.from_game` 评估；转牌（≤44 组合）与河牌（精确单次）直接枚举，保证同 `seed` 回放结果逐帧误差 = `0`；同步产出面向孩子的 `ProbabilityBreakdown`（去重补牌 Outs 列表与分类、剩余未知牌数、二四法则心算估值、能量豆底池赔率比值、苏格拉底分步反问脚手架与费曼教小熊校验锚点）；
  - **PHH 兼容事件流与分叉重演**：同步导出标准 PHH 字段与 ThreeSeats 扩展字段（`think_ms, tags, notes, branch_parent_id, tournament_meta`）；提供 `fork_hand_from_action(hand_log, action_index, override_action)` 供「时光重演师」无缝重演任意节点。

### 3.2 雇佣制角色注册表与白话词典（`backend/threeseats/roster`）
- **声明式角色卡 `RosterCharacter`（Pydantic 模型 + JSON 配置）**：定义 `id / kind (coach | sparring_bot) / name / min_level / unlock_cost_beans / persona_prompt / bot_policy (vpip, pfr, af, fold_to_cbet) / drill_template / fallback_lines`，热插拔扩展 L1–L4 能力。
- **版本化白话词典 `glossary.json`**：每条含 `term_id / zh_plain / zh_pro / en_term / one_line_example / min_level`，同时驱动前端白话切换与服务端 `Output Guard` 专业词正则拦截。

### 3.3 家庭账户、防沉迷闸门与房间同步（`apps/server`）
- **家庭账户与设备绑定**：
  - 预置 `users` 表：`owner`（`admin`）、`kid1`（`member`）、`kid2`（`member`）（初始名称与新增成员可通过环境变量或家长界面自定义），接口为 `GET /api/auth/me`、`POST /api/auth/bind`、`POST /api/auth/unbind`、`PUT /api/auth/pin`、`PATCH /api/users/:id`。
  - 鉴权采用 `HttpOnly + SameSite=Lax` HMAC-SHA256 签名 Cookie（服务端自动生成 `auth_secret` 存 `settings` 表）；家长 PIN 采用 `PBKDF2-HMAC-SHA256`（120,000 轮随机盐）存储。
  - **防切号闭环**：设置家长 PIN 后，绑定 `owner` 与**非 `admin` 设备解绑切号**均强制校验 PIN；所有 `admin` 专属接口（防沉迷配置、临时加时、AI 路由设置、家长小抄、`X-View-User` 跨视角查看）对 `member` 统一返回 `403`。
- **服务端权威防沉迷闸门（`AntiAddictionGuard`）**：
  - 按 `(user_id, play_date)` 在 SQLite `daily_usage` 表实时累计 `active_seconds`、`hands_played`、`continuous_seconds`、`rest_until_ts`、`bonus_minutes`、`bonus_hands`。
  - 仅在牌桌处于活跃对局/闯关状态且心跳在线时按 `10s` 粒度累加有效时长（看只读复盘不扣游玩时长）。
  - **柔和拦截**：发每一手新牌前（`dealNextHand`）与进入闯关前执行服务端硬校验；剩余 `≤5 分钟` 或 `≤3 手` 触发教练温柔收尾提示；达到上限或命中宵禁/护眼休息期时，允许当前进行中的手牌正常结算，随后拒绝发下一手并下发 `LIMIT_REACHED`（含原因、解锁时间与今日战果摘要）。
- **任意人数成局与状态同步**：
  - 服务端权威支持 `1~3` 位真人任意组合开桌（单人桌自动补足 2~5 位陪练 Bot），支持牌手中途预约加入/安全离座（下一手生效）。
  - **视图裁剪中间件（防偷看铁律）**：广播 `RoomSnapshot` 前按 WebSocket 绑定的 `user_id / seat_id` 动态裁剪——`hand_ended === false` 时除明牌教学公开牌外，他人底牌一律置为 `null`；`hand_ended === true` 后再解锁上帝视角与胜率曲线。
  - **断线/锁屏自愈**：客户端每 `5s` 发心跳；多人桌中某设备 `>30s` 无心跳时自动标记 `away`，并在家长端弹出「一键暂停 / 家长代管 / 托管给陪练 Bot」。

### 3.4 AI 教练双轨路由与防过载设计（`apps/server/src/coach`）

严格执行**「算力与语言解耦」**：服务端先由引擎生成 `CoachEventPacket`（包含全部确定性数值与分类标签）+ 从 SQLite 实时聚合的 5 字段 `PlayerCoachContext`，再按路由表分发：

| 调用层级 | 触发场景 | 主通道 | 兜底通道 | 超时与并发策略 |
| :--- | :--- | :--- | :--- | :--- |
| **热路径（Hot）** | Bot 人设台词、送死跟注轻刹车、点「问教练」反问、即时夸奖 | 可配：`pi_rpc`（`pi --mode rpc --no-tools`）/ `openai_compat`（Flash 类快模型）/ `local_fallback` | `LocalRuleFallback`（本地变体句库） | 异步不阻塞操作；**硬超时 `1.5s`** 自动熔断切本地句库 |
| **深度路径（Deep）** | 开局 15s 微目标、战局影院高光解说、孩子赛后复盘、家长 3 行幕后小抄、进阶特训总结 | 可配：`geminidock`（本机回环串行队列）/ `openai_compat` / `gemini_api` / `pi_rpc` | ① 次选 Provider → ② `LocalRuleFallback` 确定性复盘模板 | 串行限流队列防压垮本地槽位；超时 `15s` 自动降级 |

- **输出硬校验器（Output Guard）**：
  1. JSON Schema 强校验（`verdict ≤ 30字`、`question ≤ 35字`、局内提示 `≤ 35字`、Bot 台词 `≤ 18字`）；
  2. 白话词表正则扫描：L1/L2 出现未解锁英文/专业词直接拦截重写或回退模板；
  3. 禁代打拦截器：局内「问教练」输出命中指令性短语（如「你应该跟注」「直接全下」「快弃牌」）直接拦截回退反问模板；
  4. 打扰预算计数器：房间内存记录近 5 手主动插话次数，`≥1` 次或上一手刚插过话则静默跳过。

### 3.5 数据存储（SQLite 单真源 + 轻账户/防沉迷表）
保持单一事实手牌日志 `hands`（**绝不建双轨手牌账本**），配合极简账户与防沉迷配额表：
- `users(id TEXT PK, name TEXT, role TEXT, avatar_color TEXT, level INTEGER, beans INTEGER, unlocked_roster_json TEXT, active_coach_id TEXT, created_at TEXT)`
- `settings(key TEXT PK, value_json TEXT)`（存 `auth_secret`、`admin_pin_hash`、各孩子防沉迷配额 `guardrails:<user_id>`）
- `daily_usage(user_id TEXT, play_date TEXT, active_seconds INTEGER, hands_played INTEGER, continuous_seconds INTEGER, rest_until_ts INTEGER, bonus_minutes INTEGER, bonus_hands INTEGER, PRIMARY KEY(user_id, play_date))`
- `hands(hand_id TEXT PK, session_id TEXT, started_at INTEGER, seed INTEGER, level INTEGER, branch_parent_id TEXT, phh_json TEXT, summary_json TEXT, tags_json TEXT, notes_json TEXT)`
- 欢乐名场面、技术复盘、家长小抄、每位孩子的 `PlayerCoachContext` 5 字段记忆全部通过 SQL 按 `user_id` 聚合查询 `hands` 实时生成；提供 `/api/export/hands.json` 一键导出备份。

---

### 3.6 Hermes + 飞书双向管理桥（`backend/threeseats/admin_cli.py`）
- **出站推送（ThreeSeats → 飞书）**：当孩子提交加时/解锁申请或散场生成家长 3 行小抄时，异步执行本机 `hermes send --to feishu "<内容>"`（复用 Hermes 已有飞书凭据，零重复配置；失败仅记日志不阻塞牌桌）。
- **入站授权（飞书 → Hermes → ThreeSeats）**：暴露仅限本机调用的 CLI `uv run threeseats-admin`（支持 `status` / `grant --user <id> --minutes <m> --hands <h>` / `set-limit` / `set-level` / `unlock-roster`），并附轻量 Hermes Skill；更新 SQLite 后通知本机 `127.0.0.1:3890/api/internal/reload-guardrails`（仅环回地址放行）实时广播解锁正在等待的平板端 WebSocket。

---

## 4. 分阶段交付路线图（M0 → M3）

| 里程碑 | 交付内容 | 独立验收门禁 |
| :--- | :--- | :--- |
| **M0：确定性底座** | `pyproject.toml` + `backend/threeseats/engine`（基于 `pokerkit`）+ `backend/threeseats/roster`（首批角色卡 + `glossary.json`） | ≥30 组 TDA 边界 Golden Cases 全绿；10,000 手随机压测筹码守恒 0 误差；同 `seed` 回放与分叉重演 0 误差；白话词典与角色 Schema 全检通过 |
| **M1：4 设备可玩闭环** | `backend/threeseats/{db,server,admin_cli.py}` + `frontend/` PWA（`ai_reader` 同款家庭账户与家长 PIN + 防沉迷闸门 + 1~3 真人任意成局 + 3 分钟闯关 + 断线代管 + `threeseats-admin` CLI & `hermes send` 推送 + 首批 1 启蒙教练 & 3 性格陪练本地句库） | Mac mini 部署 + 防火墙放行 + Tailscale `:8890` 实测；单人/双人/三人桌均打完 10 手零卡死；非 admin 越权与无 PIN 切号 100% 403；防沉迷到点硬锁无法靠刷新绕过；`threeseats-admin grant` 实时解锁平板 |
| **M2：全程 AI 教练 + 飞书审批** | `GeminiDock` 串行泳道 + `pi --mode rpc` 常驻热路径 + Output Guard + 战局影院投票 + 家长幕后小抄自动推飞书 + Hermes 飞书审批 Skill | 20 手模拟局：主动弹窗 ≤4 次、零代打、零未翻译术语、局内延迟不阻塞操作；断网/关 Gemini.app 时 100% 平滑降级；飞书自然语言加时端到端跑通 |
| **M3：进阶教练热插拔** | 上新 3 位进阶角色卡与特训模板：选牌侦探教练（10 手闪电特训 + 贴纸图鉴）、时光重演师（节点分叉重演）、赛事教练（10 分钟涨盲赛） | 零修改核心结算引擎，仅通过新增 `roster` 配置与前端特训视图完成接入；分叉重演日志正确关联 `branch_parent_id` |
