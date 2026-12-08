# 手机网页版抢场 · 设计文档（v2）

- 日期：2026-12-09
- 状态：**待用户批准**（批准前不开工实现）
- 修订：v2 已吸收独立 builder 评审的 20 条意见；新增「纯手机可行性」实测结论（§12）
- 关联：现有 Python 自动抢场工具（本仓库）；每日自动运行已停用，改为人工触发

## 1. 意图与为什么

每晚 20:00 抢「后天」的羽毛球场地。现工具（Python + 钉钉 token + watch 循环）已验证能抢到，但要求电脑在 20:00 保持清醒并运行 Python；用户的实际场景是 20:00 时人在校园网内、手机在手边，电脑不一定开着。

目标：把「20:00 那一刻的执行」搬到手机浏览器——电脑只在傍晚产一次 token，之后手机独立完成对时、抢场、邀请同伴。用户已选定「手机网页版」（否决鸿蒙原生 App 与「手机遥控电脑」两条路）。

## 2. 目标

- G1 手机浏览器打开即用：单个 HTML 文件，内联 CSS/JS，无外链、无构建、无后端。
- G2 以服务器时间为准：`POST /client/post_server_time` 对时。实测服务器比本机快约 2024–2038ms，不校时的后果是本地 20:00 时服务器已 20:00:02，直接错过放号瞬间。
- G3 全自动执行：倒计时 → 20:00 轮询 → 选场 → 下单 → 10 分钟内自动邀请同伴 → 显示结果。
- G4 安全：页面**硬编码** dryRun=true 起步；真实下单需「勾选 + 输入确认」双确认；硬上限 1 单 / 最多 2 连时段 / 只打目标日期。
- G5 两种交付：①电脑局域网页面（默认，扫码即用、token 自动带入）；②HTML 存手机本地打开（粘贴 token）。同一份文件。
- G6 可验证：只读「自检」+ 演练模式 + 一次真实抢场验收（由用户执行，见 §8 T4）。

## 3. 非目标

- 不做鸿蒙原生 App（1–2 周，token 与后台限制与网页版相同）。
- 不做公网托管（页面持有用户 JWT，第三方静态站有脚本注入风险）。
- 不做自动登录：CAS 入口 `https://sportmeta.hdu.edu.cn/gymbook/authcertify/login?env=h5` 两次复查仍 502；token 唯一来源是电脑钉钉免登。
- 不做纯手机端产 token（实测写接口强制鉴权，见 §12）。
- 不做每日无人值守自动运行（用户要求停）。
- 不改现有 CLI / 桌面版 / 计划任务；新功能独立目录。
- 不做多账号、取消、改约（取消计入每周 4 次处罚）。

## 4. 反目标（出现即失败）

- A1 重复/超量下单：同日同时段 2 单，或总单数 > 1。
- A2 抢错对象：日期不是「放号日 + 2 天」，或场地/时段不在目标范围。
- A3 token 泄露：页面引第三方资源、token 写 localStorage/云剪贴板/发往非校方域名。
- A4 误报成功：界面显示成功但无订单；或邀请失败无告警（10 分钟后自动取消）。
- A5 失控请求：间隔过短/窗口过长导致风控或 400 风暴。

## 5. 约束（硬条件）

- C1 token 只能电脑钉钉 PC 抓取（`tools/refresh_token.py`，重开微应用标签页触发 dingtalk_login），JWT TTL 实测 5.00h，exp 在 payload → **建议 18:00 后产 token**，太早会在 20:00 前过期。
- C2 跨域：已实测 POST 与 OPTIONS 预检均通过。POST 带 `Origin: null` / `Origin: file://` 回显 Access-Control-Allow-Origin 且 allow-credentials: true；OPTIONS 预检（`Origin: http://192.168.x.x:8787`、`null`、`file://` 三种）返回 200，回显 ACAO，`Access-Control-Allow-Headers` 含 `authorization,content-type`，`Access-Control-Allow-Methods` 含 `POST,OPTIONS`，`Access-Control-Max-Age: 86400`（Chromium 单次预检缓存上限 2h，故 18:00 产 token 后到 20:00 之间最多只需一次预检）→ 10s 窗口内有效尝试数与 Python 基本一致，跨域不构成风险（实测脚本见交付说明）。
- C3 手机 20:00 必须在校园网（sportmeta.hdu.edu.cn → 192.168.101.252 校内地址，4G/校外不可达）。
- C4 后台节流：页面必须前台、不锁屏。Wake Lock 只在 secure context 可用——`file://` 在 Chromium 视为 potentially trustworthy（可能可用），`http://192.168.x.x` 不是；「静音循环 video 防锁屏」无稳定保证。P1 先做 10 分钟真机探测页，不通过则 P2 前改方案。
- C5 放号 20:00（服务器时间），目标日期 = 放号日 + 2。放号前 poll_early_ms=3000 期间的 400「预约日期超过限制」是**预期结果**，不是异常，不得因此停止。
- C6 现有 Python 是权威实现（`src/adapters/hdu_real.py`、`src/booking.py`），JS 1:1 复刻；允许偏差必须逐条列出（见 §7.4 末）。
- C7 技术栈：原生 HTML/CSS/JS，无框架无 CDN；电脑端 Python 仅 stdlib + 现有依赖（二维码用纯 Python 的 segno，仅电脑工具用，写入 requirements-dev.txt）。

## 6. 方案取舍（对话中已定）

| 方案 | 结论 | 理由 |
|---|---|---|
| A 手机网页版 | **选定** | 唯一让手机在 20:00 独立执行、成本最低（约 2–3 天）的路径；跨域已验证 |
| B 鸿蒙原生 App | 否决 | DevEco+签名 1–2 周；token 仍靠电脑、后台定时仍受限 |
| C 手机遥控电脑 | 否决 | 20:00 仍依赖电脑在线，没解决原问题 |
| D 纯手机（含产 token） | v1 不做 | 写接口强制鉴权（§12 实测 401），token 唯一来源是钉钉免登；候选路径均未验证 |

## 7. 设计

### 7.1 组成

1. `mobile/book.html` —— 单文件页面（内联 CSS + inline classic script，执行逻辑用注释标记切成可抽取区块供 Node 单测）。
2. `tools/mobile_token.py` —— 电脑端：确保 token（复用 `tools/refresh_token.py`）→ 校验 → 生成二维码 → 打印剩余时间；默认起局域网服务，`--plain` 只出裸 payload 二维码。
3. `tests/test_mobile_logic.mjs` —— Node 24 `node --test`，从 book.html 抽取引擎脚本测纯函数。
4. `docs/手机网页版.md` —— 每晚使用流程与故障决策树。

### 7.2 页面状态机

idle（无 token）→ ready（token 有效 + 对时完成 + 显示目标日期）→ armed（倒计时）→ running（20:00 后轮询）→ done（成功/窗口用完）。
任意时刻可 STOP；STOP 只停轮询，不取消已有订单。

- token 来源优先级：URL fragment `#p=<base64url 无 padding JSON>` > 手动粘贴 > sessionStorage（当日，try/catch，file:// 下可能不可用）。
- 导入校验：v=1、token 三段、openid 非空、按服务器偏移换算后 exp > release + 15min；导入成功立即 `history.replaceState` 清 fragment（try/catch），只把 payload 存 sessionStorage。
- 不写 localStorage/cookie；过期时红字「回电脑重产 token」。
- 打开页面时若已过 20:00：沿用 Python 语义（下次放号=明晚），但**必须显式提示**「今晚窗口已过，已切换到明晚 20:00 抢 X 日」，不得静默倒计时。

### 7.3 数据流

电脑（18:00–19:5x 任一时点，人不必守着）：
```
python tools/mobile_token.py            # 默认：局域网服务 + 二维码指向 http://<PC-IP>:8787/#p=<payload>，扫一次直接就位
python tools/mobile_token.py --plain    # 兜底：裸 payload 二维码 PNG / 打印文本 / state/token_payload.txt（用完即删）
```
payload = `{v:1, token, openid, nickname, phone, exp}`（来自 state/token.json，经 `/client/post_order_info` 校验）。
Windows 防火墙需放行 8787/TCP 入站，否则手机连不上。

手机：
解析 token → 对时（3 次取最小 RTT）→ 预热查（venue_info/site_situation）→ 倒计时 → 20:00 轮询 → 下单 → 邀请 → 结果面板。

### 7.4 JS 引擎契约（对齐 Python）

- `BASE=https://sportmeta.hdu.edu.cn/book`；全部 POST JSON；头 `Content-Type: application/json` + `Authorization: Bearer <token>`；`credentials: 'omit'`；每请求 AbortController 4s 超时 + 单轮预算。
- 对时：3 次 `/client/post_server_time`，取往返最小的一次，offset = server − (t0+t1)/2（秒，正数=服务器快）；ready 时一次，20:00 前 60s 再补一次；本地触发 epoch = release_server − offset。日期用 UTC+8 显式换算，不信手机时区。
- 目标：release = 下一个 20:00:00（服务器时间），date = release 日 + 2（对应 `booking.resolve_target`）。
- 候选生成（对应 `hdu_real.list_options`）：
  - `post_venue_info` → time_list / rest_list / base_price（按日期缓存一次）
  - `post_site_situation` → 每片 site_id 的 book_time_list / oci_time_list（每轮 refresh）
  - n_iv = len(time_list) − 1；`open(i) = ((i in rest) == (i in oci)) && !(i in book)`
  - 连续段切分后，**每个起点**各生成候选：`for pos, start_i in enumerate(run): span = min(max_span, len(run) - pos); idxs = range(start_i, start_i + span)`（与 Python 一致，不是每段只取一条）；价格 = base_price × 时长。
- 排序（对应 `booking.rank`）：`(slot_rank, court_rank, court_name, start)`，court_name 用**字符串**升序（"10号场" < "8号场"，与 state/bookings.json 两条真实订单一致，别改数值排序）。
- 下单（对应 `hdu_real.book`）：
  1. `creat_book_info {orderData}`；201 → 失败；400 且消息含「超过限制」→ 放号未开始，中止本轮继续等；其它非 200 → 本轮失败。
  2. 200 且 available_times 非空 → 按连续段**顺序**逐个试 `creat_order`，**首个成功即停**（其余段不订，严格 1 单，对齐 A1）；否则 conflict 非空 → 失败；否则整段下单。
  3. `creat_order` 成功判定逐字照抄 `src/adapters/hdu_real.py:268`：`status == 200 and (detail or order_num or not msg)`；order_num 缺失则 `post_order_info` 回查（同 date + site_id，creat_time 最新）。
- 邀请（对应 `hdu_real.invite`）：companions 中纯数字(8 位+)直接当 proc_uid；否则 `friends_out_of_order` 昵称匹配；`add_playing_partner {order_num, openid, proc_uid:[uid]}`；成功 = 200 且无 message 且 status != −1。下单成功后**同一 tick** 发起邀请。
- 轮询（对应 `booking.watch`）：提前 poll_early_ms=3000 开始；放号后窗口 retry_window_ms=10000；间隔 150ms×[0.85,1.15]；每轮最多试 max_attempts_per_round=8 个候选。
- 错误处理：401 立即停并红字提示；5xx/网络错误/超时**继续到窗口结束**（不得 3 轮就放弃）；只在本轮候选全失败时进入下一轮。
- 允许偏差（相对 Python）：命中即邀（Python 是结束后统一邀）、每请求 4s 中断、ready/开抢前各一次对时补测。

### 7.5 UI（最小可用）

- 顶部状态条：状态灯、token 剩余时间、对时偏移、目标日期与放号倒计时。
- 配置区 v1 **全部只读**，展示 `config.yaml` 当前值（slots ["18:00","19:00"]、courts []、max_span 2、max_bookings 1、companions ["31001801439"]）；未调好前不开放页面内编辑。
- 按钮：自检（只读）、演练一次、真实开抢（勾选 + 输入「抢」确认）。
- 日志面板：每轮请求/下单/邀请，服务器时间戳。
- 结果卡：日期/时段/场号/order_num/邀请状态；失败原因 + 重试邀请/重试按钮（含义需在 UI 上写清）。
- 移动优先：单列、大按钮、字号 ≥16px、无横向滚动。

### 7.6 每晚使用流程

1. 18:00–19:5x，电脑跑 `python tools/mobile_token.py`（默认局域网模式）。
2. 手机扫码打开页面，显示 ready（目标日期、剩余时间）。
3. 19:5x 打开页面保持前台、不锁屏（按 P1 探测结果给指引）。
4. 20:00 自动执行；页面显示结果，成功即已自动邀同伴。
5. 故障决策树（写进 docs/手机网页版.md）：token 过期/自检失败 → 回电脑重产；局域网扫不到 → 改用 --plain + 粘贴；页面被系统杀掉 → 重开页面会提示「今晚窗口是否已过」。

### 7.7 安全与防呆

- **页面硬编码 dryRun=true**（与 config.yaml 的 dry_run: false 解耦，避免照搬默认值直接真抢）；真实模式双确认。
- 硬上限：1 单、≤2 连时段、只打目标日期；候选按 (slot,court,start) 去重；成功订单号记内存 + sessionStorage。
- 真实模式 arm 前先 `post_order_info` 查目标日是否已有订单（只读请求）：已有 → 直接进邀请流程/拒绝重复开抢。
- 邀请失败：红色告警 + 10 分钟倒计时 + 「重试邀请」按钮；sessionStorage 存 `{order_num, order_date, created_at}`（不含 token），刷新后可续邀。
- 页面零外链（无 CDN/字体/统计），避免第三方脚本接触 token。
- 剪贴板写入默认关闭（Windows 云剪贴板会外泄 token）；state/token_payload.txt 用完即删。

## 8. 测试

- T1 JS 单测（`node --test`）：open 区间公式、连续段切分与每起点候选、rank 排序（含字符串场号序）、orderData 字段、release/日期换算、creat_order 成功判定、邀请成功判定。
- T2 只读联调：真机/桌面浏览器用真 token 跑自检，候选列表与 `python -m src.cli list --date <目标日>` 一致（builder 负责）。
- T3 演练：dryRun 模式在 20:00 跑一遍，确认零写请求（网络面板/日志核对）。
- T4 真实验收：**由用户在配合的晚上执行**（JS 版写接口首次真调用；中途失败可能留 10 分钟未邀请自动取消单）。与用户确认后再做。
- T5 边界：token 过期/缺字段、断网、切后台、接口 502、已过 20:00 打开。
- 不做：真实下单后取消（计入处罚）。

## 9. 风险与对策

| 风险 | 对策 |
|---|---|
| 华为浏览器后台/锁屏冻结定时器 | P1 先做 10 分钟真机探测页（`navigator.wakeLock` 可用性 + 请求结果 + 系统屏幕超时指引）；不可用则 P2 前改方案；至少保证倒计时可见 |
| 局域网扫不到电脑（AP 隔离/防火墙） | 备路径 --plain + 粘贴；防火墙放行 8787/TCP |
| file:// 下 fetch 被拦 / 预检失败 | **已实测通过**：OPTIONS 200，`Origin: null` / `file://` / `http://192.168.x.x:8787` 均回显 ACAO，allow-headers 含 authorization，max-age 86400；file:// 与局域网两条路径都可行 |
| 二维码扫不出 | --plain 兜底：PNG/文本/文件粘贴；注意 --serve 的 URL 比裸 payload **更长**，扫码失败时优先裸 payload |
| 时间误差 | 服务器对时 + 开抢前补测 + 只在 release 后打；放号前 400 视为正常 |
| 频率过高 | 间隔 ≥150ms、窗口 ≤10s、每轮 ≤8 候选，与 Python 一致；注意预检可能使实际速率下降 |

## 10. 分阶段与验收

- P0 本文档 → 用户批准
- P1 页面骨架 + token 导入 + 自检 + 对时 + 倒计时 + 跨域预检实测（已完成：OPTIONS 200/max-age 86400）+ Wake Lock 真机实测（待用户）
- P2 下单/邀请引擎 + 安全开关 + Node 单测
- P3 电脑端 token 工具（默认局域网、--plain 兜底）
- P4 真机联调（局域网可达性、file://、锁屏行为）
- P5 使用文档 + 提交

验收：某晚用户在手机上真实抢到 1 单 2 连时段并自动邀请到同伴（无人在电脑前）。

## 11. 留给 builder 自决（标注假设）

- 二维码实现：segno（纯 Python、无依赖）；未安装则提示 pip install 并降级为文本，写入 requirements-dev.txt。
- 局域网服务端口 8787、只监听内网、只返回 book.html 与 payload；URL fragment 用无 padding base64url。
- 单文件 vs 拆 engine.js：优先单文件（便于发手机）；若拆文件注意 file:// 下 ES module 被 CORS 拦，只能 classic script。
- 是否加只读「我的订单」面板（可选，不纳入验收）。

## 12. 纯手机可行性（2026-12-09 实测，回答「可不可以从头到尾都用手机」）

- **结论：v1 做不到。**
- 实测：`POST /client/creat_book_info` 带空/假/过期三种 token 均 401——
  - 无 token：`{"error": "未登录或缺少 token"}`
  - 假 token：`{"error": "无效 token"}`
  - 过期真 token：`{"error": "登录信息已过期"}`
  读接口（post_server_time / post_venue_info 等）无需鉴权，但写接口强制校验 → 手机必须有当天有效的学校 JWT。
- token 唯一已知来源是钉钉 PC 微应用 localStorage（`tools/refresh_token.py`：重开标签页即触发 dingtalk_login 并写 localStorage）。
- 纯手机候选路径（均未验证，v1 不做）：
  1. 在手机钉钉里打开我们自己的页面，调 `dd.runtime.permission.requestAuthCode({corpId})`，把返回的临时码 POST 给学校的 `/client/dingtalk_login` 换 token。前提：页面需 https 托管、钉钉对未注册页面放行 JSAPI——不确定。
  2. 钉钉扫码登录（OAuth2 授权码）→ 复用学校登录接口；需要学校应用的 clientId/appKey，仓库里没有。
  3. 手机端抓包/调试取 token：需 root 或 USB 调试环境，不现实。
- v1 折中：电脑只在傍晚跑一条命令产 token（人不必在电脑前），手机完成 20:00 全流程。若以后要做纯手机，第一步先验证路径 1。
