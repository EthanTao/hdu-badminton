# 手机网页版抢场 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.
>
> **状态（2026-12-09）：Task 1–5 已全部实现并通过测试**（`node --test tests/mobile_engine.test.mjs` 33 passed；`python -m pytest tests/ -q` 51 passed）。使用说明见 `docs/手机网页版.md`；真机验收（锁屏/Wake Lock、dry run、真实一晚）待用户执行。checkbox 保留为历史记录，未逐条勾选。

**Goal:** 让用户在手机浏览器里完成 20:00 的对时、抢场、邀请同伴，电脑只在傍晚跑一条命令产生 token。

**Architecture:** 单文件 `mobile/book.html`（内联 CSS + 两段内联 classic script）。纯逻辑放在 `/*@engine:start*/ ... /*@engine:end*/` 标记块里，定义 `HduEngine`，Node 测试从 book.html 抽取该块用 `new Function` 求值，因此产品无需构建步骤、可整个文件发到手机。DOM/网络层在后面的 UI script 里，调用 `HduEngine.runWatch` 并注入 fetch 适配器。电脑端 `tools/mobile_token.py` 负责产 token、校验、编码成 URL fragment payload、起局域网服务并出二维码。

**Tech Stack:** 原生 HTML/CSS/JS（无框架、无外链）；Node 24 `node --test`（.mjs，无 npm 依赖）；Python 3.11+ / httpx / pytest；二维码用 segno（可选，缺失降级文本）。

**Spec:** `docs/superpowers/specs/2026-12-09-mobile-web-design.md`

## Global Constraints

- 页面零外链：book.html 内不得出现任何 `http(s)://` 的 src/href/import，唯一允许的接口域名字符串是 `https://sportmeta.hdu.edu.cn/book`（用于 fetch）。
- 不使用 localStorage / cookie / 剪贴板（默认）；token 只放 sessionStorage 与内存。
- 安全默认：`dryRun` 恒以 true 启动，真实模式需勾选 + 手动输入「抢」；单次运行最多 1 单（maxBookings=1）。
- 配置只读：页面内的 CONFIG 从 config.yaml 抄来并标注只读，不提供编辑。
- 所有时间计算用 UTC+8 显式换算，不信任手机时区；服务器偏移单位内部统一为毫秒（服务器比本地快为正）。
- 与 Python 对齐的判定必须逐字复制：`creat_order` 成功 = `status==200 && (detail || order_num || !msg)`；邀请成功 = `http==200 && !message && status!=-1`；放号前 400「超过限制」= date_not_open（中止本轮，不中止 watch）。
- 测试命令：`node --test tests/mobile_engine.test.mjs`；`python -m pytest tests/test_mobile_token.py -q`。
- 提交信息用中文 `feat:`/`test:`/`docs:` 前缀。

## Review Focus

1. token 过期/缺失时打开页面 → 必须红字「回电脑重产 token」，不得静默倒计时 —— Task 1 `tokenUsable`。
2. 19:5x 打开时 release 已过（或跨日）→ 必须显式提示「今晚窗口已过，切换到明晚 20:00 抢 X 日」—— Task 1 `resolveRelease`。
3. 页面被切后台/系统杀掉后重开，20:00 窗口已过 → 不得再发写请求 —— Task 2 `runWatch` deadline 测试。
4. 放号后部分时段被占（`available_times` 非空）→ 只下 1 单、首个成功即停 —— Task 2 `bookVerdict`/分组测试。
5. 5xx/网络错误 → 不能在窗口结束前放弃 —— Task 2 runWatch 连续失败测试。

---

### Task 1: 页面骨架 + 引擎纯函数 + Node 测试

**Files:**
- Create: `mobile/book.html`
- Create: `tests/mobile_engine.test.mjs`

**Interfaces:**
- Produces: 全局 `HduEngine`，字段：
  - `decodePayload(b64url: string) -> {ok:true, payload} | {ok:false, error:string}`（base64url 无 padding，JSON UTF-8；payload={v,token,openid,nickname,phone,exp}）
  - `encodePayload(obj) -> string`（仅调试用，与 Python `encode_payload` 字节级一致）
  - `serverOffsetMs(samples: {t0:number,t1:number,server:number}[]) -> number`（选 t1-t0 最小者，返回 server*1000 - (t0+t1)/2）
  - `resolveRelease(nowServerMs: number, releaseHHMM="20:00", dayOffset=2) -> {releaseMs:number, dateStr:string}`（now 按 UTC+8 解释；release<=now 则 +1 天；dateStr=release 日 +dayOffset）
  - `tokenUsable(payload, nowServerMs, releaseMs) -> boolean`（payload.exp*1000 > releaseMs + 15*60*1000）
  - `openMask(nIv, rest:number[], oci:number[], book:number[]) -> boolean[]`（`(i in rest)==(i in oci) && !(i in book)`）
  - `splitRuns(mask:boolean[]) -> {startIdx:number, indices:number[]}[]`
  - `buildCandidates({times, rest, oci, book, basePrice, siteId, maxSpan}) -> cand[]`，cand={siteId,courtName:`N号场`,indices,start,end,price,left:1}（每个起点一条，span=min(maxSpan,len(run)-pos)，end=times[last+1]，price=round(basePrice*hours,2)）
  - `rankCandidates(cands, {slots, courts}) -> cand[]`（过滤 left<=0 / courts / slots，排序键 (slotRank, courtRank, courtName 字符串, start)）
  - `makeOrderData({payload, dateStr, siteId, cand, venueName, venueType}) -> orderData`，字段顺序与 Python 一致：openid,nickname,phone,date,venue_name,venue_type,site_id,total_price,time_list,start_time,end_time
  - `bookVerdict(httpStatus, body) -> {kind:'proceed', available?:number[], conflict?:number[]} | {kind:'date_not_open'} | {kind:'fail', message}`
  - `creatOrderOk(httpStatus, body) -> {ok:boolean, orderId?:string}`
  - `inviteOk(httpStatus, body) -> boolean`
  - `nextDelayMs(intervalMs, rng:()=>number) -> number`（interval*(0.85+0.3*rng)）

- [ ] **Step 1: 写失败测试** `tests/mobile_engine.test.mjs`（`node:test`+`node:assert/strict`），从 `mobile/book.html` 读文本、截 `/*@engine:start*/`…`/*@engine:end*/` 之间内容，`new Function(code+"; return HduEngine")`；若不存在的断言直接失败。覆盖：decodePayload 中英昵称往返与坏输入、serverOffsetMs 三样本取最小 RTT、resolveRelease 三例（19:00→今天20:00/date+2；20:00:00→明天20:00、date=明天+2；21:00→明天）、tokenUsable 过期/差 10 分钟/可用、openMask 匹配 Python 实测（rest={0,1,2,3,9,10,11,12}、oci={5,6,7,8,10,11,12}、book={4,10,11,12} → open 全 false）、splitRuns [4,5,7,8]、buildCandidates 每个起点条数（run=[4,5,7,8], maxSpan=2 → 5 条，含 4-6/4-7/5-7/7-9/8-10 语义：start,end 取 time_list）、rank 字符串场号序（"10号场"<"8号场"）、makeOrderData 字段/结尾时间、bookVerdict 201/400超过限制/400其它/200 available/200 全冲突、creatOrderOk（200+status:-1 但 detail 存在 → true；200+message+无 detail → false?? 按公式：200 && (detail||orderNum||!msg) → msg 非空且无 detail → false）、inviteOk 三例、nextDelayMs 区间。
- [ ] **Step 2: 跑测试确认失败**：`node --test tests/mobile_engine.test.mjs`，期望 `ENOENT mobile/book.html` 或 `HduEngine is not defined`。
- [ ] **Step 3: 写 `mobile/book.html` 骨架**：head/meta viewport/内联样式变量；body 里占位 `<div id="app">`；含标记块的内联 script，实现上述函数（不得引用 DOM/window/fetch）；再一个空的 UI script 占位。价格用 `round(basePrice*hours, 2)`，hours=(分钟差)/60。
- [ ] **Step 4: 跑测试通过**。
- [ ] **Step 5: 提交**：`git add mobile/book.html tests/mobile_engine.test.mjs && git commit -m "feat(mobile): 抢场引擎纯函数与 Node 测试"`。

### Task 2: `runWatch` 调度循环 + 测试

**Files:**
- Modify: `mobile/book.html`（engine 块内新增 runWatch）
- Modify: `tests/mobile_engine.test.mjs`

**Interfaces:**
- Produces: `HduEngine.runWatch({cfg, adapter, clock}) -> Promise<{results, attempts, stoppedReason}>`
  - `cfg`={releaseMs(server ms), dateStr, pollEarlyMs=3000, windowMs=10000, intervalMs=150, maxAttemptsPerRound=8, maxBookings=1, slots, courts, dryRun, rng}
  - `adapter`={serverOffsetMs():Promise<number>, login():Promise<void>, listOptions(dateStr):Promise<cand[]>, book(cand,{dryRun}):Promise<{ok,orderId?,dateNotOpen?,message?}>, invite(orderId):Promise<{ok,message?}>, onLog?(level,msg)}
  - `clock`={now():number (本地 ms), sleep(ms):Promise<void>}
  - 行为：offset=await adapter.serverOffsetMs()；login；localRelease=releaseMs-offset；睡到 localRelease-pollEarlyMs（绝不睡过 localRelease）；循环直到 results==maxBookings、或 now>localRelease+windowMs、或 401；每轮 listOptions→rankCandidates→最多 maxAttemptsPerRound 个、同 start 只约一片、成功即 push 并**立刻** invite；`dateNotOpen` 中止本轮不中止循环；异常/5xx 记录后继续；401 停止 stoppedReason='token_expired'；窗口用完 stoppedReason='window_closed'；成功 'booked'。间隔 nextDelayMs 且不睡过 localRelease。
- [ ] **Step 1: 加失败测试**：fake adapter/clock 五个用例——(a) 第一次 listOptions 就返回 2 候选、book 第一发成功 → results 长度 1 且 invite 被调 1 次、attempts 1；(b) 全部候选 dateNotOpen，直到 deadline → 不再尝试、stoppedReason='window_closed'、book 调用数==轮数且每轮 1 次（验证本轮立即中止）；(c) book 连续抛错/返回 5xx 失败直到 deadline → 调用次数 >5、stoppedReason='window_closed'（验证不提前放弃）；(d) login 前 401（adapter.login reject with {status:401}）→ stoppedReason='token_expired' 且 results 空；(e) 同一 start 两候选 → 只 book 一次。(f) 司钟：sleep 参数累计不超过到 release 距离 + 窗口。
- [ ] **Step 2: 跑测试确认失败**。
- [ ] **Step 3: 实现 runWatch**。
- [ ] **Step 4: 测试通过**。
- [ ] **Step 5: 提交**。

### Task 3: 页面 UI（token 导入/自检/倒计时/执行/结果）

**Files:**
- Modify: `mobile/book.html`（UI script + 样式）
- Modify: `tests/mobile_engine.test.mjs`（静态安全断言）

**Interfaces:**
- Consumes: `HduEngine.*`；Produces: 页面可用。
- [ ] **Step 1: 加静态断言**：读 book.html 文本——不得含 `localStorage`；不得含 `src=\"http`/`href=\"http`（仅允许 `https://sportmeta.hdu.edu.cn/book` 字符串出现，且必须出现在 fetch 的 BASE 常量里）；必须含 id：`statusBar`、`targetInfo`、`logPanel`、`resultCard`、`btnCheck`、`btnArm`、`btnStop`、`tokenBox`；必须含 `dryRun: true` 的默认配置字面量。
- [ ] **Step 2: 跑测试确认失败**。
- [ ] **Step 3: 实现页面**：token 来源 fragment>粘贴>sessionStorage；导入校验含 exp 换算；显示 token 剩余时间；对时（3 样本）与偏移；`resolveRelease` 渲染目标日期与倒计时；20:00 已过提示；自检（login→venue_info→site_situation 只读，展示候选数/top5）；`dryRun` 勾选 + 真实模式输入「抢」双确认；arm 后调 runWatch 注入 liveAdapter（fetch + AbortController 4s + Authorization + credentials:'omit' + 401 抛 {status:401}）；日志面板；结果卡（订单号/邀请状态/重试邀请按钮，sessionStorage 存 lastOrder）；STOP 按钮（AbortController）；visibilitychange 提示 + 尝试 `navigator.wakeLock`。
- [ ] **Step 4: 跑全部 Node 测试通过**；用 `node --check` 校验抽取出的 engine 块与整页 script 语法（测试里加）。
- [ ] **Step 5: 提交**。

### Task 4: 电脑端 token 工具（Python）

**Files:**
- Create: `tools/mobile_token.py`
- Create: `tests/test_mobile_token.py`
- Modify: `requirements-dev.txt`（加 `segno>=1.6`，注明可选）

**Interfaces:**
- `encode_payload(payload: dict) -> str`：`json.dumps(..., ensure_ascii=False, separators=(",",":"))` → utf-8 → base64url 去 padding。
- `build_payload(token_state: dict) -> dict`：{v:1, token, openid, nickname, phone, exp}。
- `token_expiring(state: dict, need_s: int = 10800) -> bool`。
- `ensure_token(need_s: int = 10800) -> dict`：state/token.json 缺失或快过期 → `subprocess.run([sys.executable, "tools/refresh_token.py", "--if-needed", str(need_s//60)])`；失败抛 RuntimeError。
- `validate_token(state, post=httpx.post) -> tuple[bool,str]`：POST /client/post_order_info {openid} 200 且 order_info 列表 → ok。
- `lan_ipv4() -> str`：UDP connect 8.8.8.8:80 取 sockname，失败返回 "127.0.0.1"。
- `make_handler(payload_b64, book_path) -> type[BaseHTTPRequestHandler]`：GET / → 302 到 `/book.html#p=<payload>`；GET /book.html → 200 text/html（读文件）；其它 404。日志里不打印 query。
- CLI：`--plain` 打印 payload + 写 `state/token_payload.txt`（权限 600 尽力）；默认 `--port 8787 --host 0.0.0.0` 起服务，打印 `http://<lan-ipv4>:<port>/` 与二维码（segno，缺失则文本）；`--check` 只校验打印剩余分钟。
- [ ] **Step 1: 写失败测试**（pytest）：encode_payload 往返含中文昵称、base64url 字符集且无 '='；build_payload 字段；token_expiring 边界；make_handler 用 http.client/urllib 起线程服务验证 / 302 Location 含 #p=、/book.html 200、/../ 404；args 解析（--plain/--port）。
- [ ] **Step 2: 跑测试确认失败**。
- [ ] **Step 3: 实现 tools/mobile_token.py**（服务线程用 ThreadingHTTPServer，daemon）。
- [ ] **Step 4: 测试通过**。
- [ ] **Step 5: 提交**。

### Task 5: 文档、预检取证与收尾

**Files:**
- Create: `docs/手机网页版.md`
- Modify: `HANDOFF.md`（gitignore，不提交）
- Modify: `docs/superpowers/specs/2026-12-09-mobile-web-design.md`（把 OPTIONS 预检实测结果写进 C2）

- [ ] **Step 1: 实测 OPTIONS 预检**：run_code 内 Node fetch(`https://sportmeta.hdu.edu.cn/book/client/creat_book_info`, {method:'OPTIONS', headers:{Origin, 'Access-Control-Request-Method':'POST', 'Access-Control-Request-Headers':'authorization,content-type'}})，记录 status 与 access-control-* 响应头，写进设计文档 C2 与 docs/手机网页版.md「已实测」。
- [ ] **Step 2: 写 docs/手机网页版.md**：每晚步骤（18:00 后跑 `python tools/mobile_token.py` → 手机扫码 → 保持前台 → 20:00 自动执行）、两种 token 传输方式、故障决策树（token 过期/局域网不通/file:///已过 20:00/页面被杀）、安全注意事项（仅校园网、不截图 payload、用完删 state/token_payload.txt）、真实模式双确认说明。
- [ ] **Step 3: 全量验证**：`node --test tests/mobile_engine.test.mjs`、`python -m pytest tests/ -q`、`node --check` 抽取块；确认无回归。
- [ ] **Step 4: 提交并推送**：`git push origin HEAD`（远端已配 credential.helper=wincred）。
