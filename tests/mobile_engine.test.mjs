import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import os from "node:os";
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const BOOK = path.join(ROOT, "mobile", "book.html");

function loadEngine() {
  const html = fs.readFileSync(BOOK, "utf8");
  const m = html.match(/\/\*@engine:start\*\/([\s\S]*?)\/\*@engine:end\*\//);
  assert.ok(m, "book.html 缺少 /*@engine:start*/ 标记块");
  return new Function(m[1] + "\nreturn HduEngine;")();
}

const E = loadEngine();
const H = 3600 * 1000;
const M = 60 * 1000;
// 2026-12-09 19:00:00 +08:00 的服务器时间戳（ms）
const T1900 = Date.UTC(2026, 11, 9, 11, 0, 0);

// ---------- token payload ----------
test("decodePayload 能解出中文昵称且与 encodePayload 互逆", () => {
  const payload = { v: 1, token: "a.b.c", openid: "25200226", nickname: "张三", phone: "13800000000", exp: 1790000000 };
  const s = E.encodePayload(payload);
  assert.match(s, /^[A-Za-z0-9_-]+$/);
  assert.equal(s.includes("="), false);
  const r = E.decodePayload(s);
  assert.equal(r.ok, true);
  assert.deepEqual(r.payload, payload);
});

test("decodePayload 对坏输入返回 ok:false 而不抛异常", () => {
  for (const bad of ["!!!", "eyJhIjoiYiJ9eA", "bm90LWpzb24"]) {
    const r = E.decodePayload(bad);
    assert.equal(r.ok, false);
    assert.equal(typeof r.error, "string");
  }
  const r2 = E.decodePayload("");
  assert.equal(r2.ok, false);
});

test("validatePayload 检查版本、token 三段、openid、exp", () => {
  const good = { v: 1, token: "a.b.c", openid: "25200226", nickname: "张三", phone: "", exp: 1790000000 };
  assert.deepEqual(E.validatePayload(good), { ok: true });
  assert.equal(E.validatePayload({ ...good, v: 2 }).ok, false);
  assert.equal(E.validatePayload({ ...good, token: "abc" }).ok, false);
  assert.equal(E.validatePayload({ ...good, openid: "" }).ok, false);
  assert.equal(E.validatePayload({ ...good, exp: 0 }).ok, false);
  assert.equal(E.validatePayload(null).ok, false);
});

// ---------- 对时 ----------
test("serverOffsetMs 取往返最小的一次", () => {
  const samples = [
    { t0: 1000, t1: 1200, server: 1000500 }, // 往返 200
    { t0: 2000, t1: 2100, server: 2000600 }, // 往返 100 -> 选中
    { t0: 3000, t1: 3300, server: 3000800 }, // 往返 300
  ];
  assert.equal(E.serverOffsetMs(samples), 2000600 - 2050);
});

test("serverOffsetMs 空样本返回 0", () => {
  assert.equal(E.serverOffsetMs([]), 0);
});

// ---------- 放号时刻 ----------
test("resolveRelease 19:00 时放号在今晚 20:00，目标日 +2 天", () => {
  const r = E.resolveRelease(T1900, "20:00", 2);
  assert.equal(r.releaseMs, Date.UTC(2026, 11, 9, 12, 0, 0));
  assert.equal(r.dateStr, "2026-12-11");
});

test("resolveRelease 恰好 20:00:00 时滚动到明天", () => {
  const r = E.resolveRelease(Date.UTC(2026, 11, 9, 12, 0, 0), "20:00", 2);
  assert.equal(r.releaseMs, Date.UTC(2026, 11, 10, 12, 0, 0));
  assert.equal(r.dateStr, "2026-12-12");
});

test("resolveRelease 21:00 时同样滚动到明天", () => {
  const r = E.resolveRelease(Date.UTC(2026, 11, 9, 13, 0, 0), "20:00", 2);
  assert.equal(r.releaseMs, Date.UTC(2026, 11, 10, 12, 0, 0));
  assert.equal(r.dateStr, "2026-12-12");
});

test("tokenUsable 要求 token 至少比放号时刻多活 15 分钟", () => {
  const releaseMs = Date.UTC(2026, 11, 9, 12, 0, 0);
  const base = { exp: Math.floor(releaseMs / 1000) };
  assert.equal(E.tokenUsable({ ...base, exp: base.exp + 16 * 60 }, T1900, releaseMs), true);
  assert.equal(E.tokenUsable({ ...base, exp: base.exp + 10 * 60 }, T1900, releaseMs), false);
  assert.equal(E.tokenUsable({ ...base, exp: base.exp - 60 }, T1900, releaseMs), false);
});

// ---------- 开放时段 ----------
test("openMask 与 Python 实测一致：rest/oci 一致且未被占", () => {
  const rest = [0, 1, 2, 3, 9, 10, 11, 12];
  const oci = [5, 6, 7, 8, 10, 11, 12];
  const mask = E.openMask(13, rest, oci, []);
  const open = mask.flatMap((v, i) => (v ? [i] : []));
  assert.deepEqual(open, [4, 10, 11, 12]);
  // 再扣掉已被预约的时段
  const mask2 = E.openMask(13, rest, oci, [4, 10, 11, 12]);
  assert.equal(mask2.some(Boolean), false);
});

test("splitRuns 切连续段", () => {
  assert.deepEqual(E.splitRuns([true, true, false, true, false, true, true]), [
    { startIdx: 0, indices: [0, 1] },
    { startIdx: 3, indices: [3] },
    { startIdx: 5, indices: [5, 6] },
  ]);
  assert.deepEqual(E.splitRuns([]), []);
});

// ---------- 候选生成 ----------
const times = Array.from({ length: 12 }, (_, k) => String(8 + k).padStart(2, "0") + ":00");
// open = {4,5,7,8}：rest 与 oci 在这些下标一致，其它下标不一致
const restV = [0, 4, 5, 7, 8];
const ociV = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10];

test("buildCandidates 每个连续段的每个起点都生成一条", () => {
  const cands = E.buildCandidates({
    times, rest: restV, oci: ociV, book: [], basePrice: 30, siteId: 10, maxSpan: 2,
  });
  assert.equal(cands.length, 4);
  assert.deepEqual(
    cands.map((c) => [c.courtName, c.start, c.end, c.indices.length, c.price]),
    [
      ["10号场", "12:00", "14:00", 2, 60],
      ["10号场", "13:00", "14:00", 1, 30],
      ["10号场", "15:00", "17:00", 2, 60],
      ["10号场", "16:00", "17:00", 1, 30],
    ],
  );
});

test("buildCandidates maxSpan<=0 表示整段", () => {
  const cands = E.buildCandidates({
    times, rest: restV, oci: ociV, book: [], basePrice: 30, siteId: 8, maxSpan: 0,
  });
  assert.deepEqual(cands.map((c) => c.indices.length), [2, 1, 2, 1]);
});

// ---------- 排序 ----------
test("rankCandidates 按时段优先级、场地优先级、场名字符串序", () => {
  const mk = (courtName, start) => ({ siteId: 1, courtName, start, end: start, indices: [0], price: 0, left: 1 });
  const cands = [
    mk("8号场", "19:00"), mk("10号场", "19:00"), mk("2号场", "18:00"),
    mk("10号场", "18:00"), mk("8号场", "18:00"),
  ];
  const r = E.rankCandidates(cands, { slots: ["18:00", "19:00"], courts: [] });
  assert.deepEqual(r.map((c) => c.courtName + "@" + c.start), [
    "10号场@18:00", "2号场@18:00", "8号场@18:00", "10号场@19:00", "8号场@19:00",
  ]);
});

test("rankCandidates 过滤 left<=0 与 target.courts", () => {
  const mk = (courtName, left) => ({ siteId: 1, courtName, start: "18:00", end: "19:00", indices: [0], price: 0, left });
  const r = E.rankCandidates([mk("10号场", 0), mk("8号场", 1)], { slots: [], courts: ["8号场"] });
  assert.deepEqual(r.map((c) => c.courtName), ["8号场"]);
});

// ---------- 下单数据 ----------
test("makeOrderData 字段与 Python _order_data 一致", () => {
  const payload = { v: 1, token: "a.b.c", openid: "25200226", nickname: "张三", phone: "13800000000", exp: 1790000000 };
  const cand = { siteId: 10, courtName: "10号场", indices: [4, 5], start: "12:00", end: "14:00", price: 60, left: 1 };
  const od = E.makeOrderData({ payload, dateStr: "2026-12-11", siteId: 10, cand, venueName: "综合馆羽毛球", venueType: "badminton" });
  assert.deepEqual(od, {
    openid: "25200226", nickname: "张三", phone: "13800000000",
    date: "2026-12-11", venue_name: "综合馆羽毛球", venue_type: "badminton",
    site_id: 10, total_price: 60, time_list: [4, 5], start_time: "12:00", end_time: "14:00",
  });
});

// ---------- 响应判定 ----------
test("bookVerdict：201 失败、放号前 400 单独识别、200 冲突拆分", () => {
  assert.equal(E.bookVerdict(201, { message: "x" }).kind, "fail");
  assert.equal(E.bookVerdict(400, { message: "预约日期超过限制" }).kind, "date_not_open");
  assert.equal(E.bookVerdict(400, { message: "其它错误" }).kind, "fail");
  assert.deepEqual(E.bookVerdict(200, { conflict_times: [], available_times: [] }), { kind: "proceed", groups: null });
  assert.deepEqual(E.bookVerdict(200, { conflict_times: [9], available_times: [4, 5, 7, 8] }), {
    kind: "proceed", groups: [[4, 5], [7, 8]],
  });
  assert.equal(E.bookVerdict(200, { conflict_times: [4], available_times: [] }).kind, "fail");
});

test("creatOrderOk 逐字照抄 Python 的成功判定", () => {
  assert.deepEqual(E.creatOrderOk(200, { data: { order_num: "A1" } }), { ok: true, orderId: "A1" });
  assert.deepEqual(E.creatOrderOk(200, { order_num: "B2" }), { ok: true, orderId: "B2" });
  assert.deepEqual(E.creatOrderOk(200, { data: { orderNum: "C3" } }), { ok: true, orderId: "C3" });
  // 公式 status==200 && (detail || order_num || !msg)：无 message 即成功
  assert.deepEqual(E.creatOrderOk(200, {}), { ok: true, orderId: null });
  assert.deepEqual(E.creatOrderOk(200, { status: -1 }), { ok: true, orderId: null });
  assert.equal(E.creatOrderOk(200, { message: "已被预约" }).ok, false);
  assert.equal(E.creatOrderOk(500, { data: { order_num: "X" } }).ok, false);
});

test("inviteOk 三例", () => {
  assert.equal(E.inviteOk(200, { status: 0 }), true);
  assert.equal(E.inviteOk(200, {}), true);
  assert.equal(E.inviteOk(200, { status: -1 }), false);
  assert.equal(E.inviteOk(200, { message: "失败" }), false);
  assert.equal(E.inviteOk(500, {}), false);
});

test("nextDelayMs 在 0.85~1.15 倍之间", () => {
  assert.equal(E.nextDelayMs(200, () => 0), 170);
  assert.equal(E.nextDelayMs(200, () => 0.5), 200);
  assert.equal(E.nextDelayMs(200, () => 1), 230);
  assert.equal(E.nextDelayMs(200, () => 0.999999), Math.round(200 * (0.85 + 0.3 * 0.999999)));
});

// ---------- runWatch 调度 ----------
function makeClock(startMs) {
  let t = startMs;
  const sleeps = [];
  return {
    now: () => t,
    sleep: async (ms) => { sleeps.push(ms); t += ms; },
    sleeps,
  };
}

function mkCand(courtName, start, end, siteId = 1) {
  return { siteId, courtName, start, end, indices: [0], price: 30, left: 1 };
}

const RELEASE = Date.UTC(2026, 11, 9, 12, 0, 0);
function baseCfg(over = {}) {
  return {
    releaseMs: RELEASE, dateStr: "2026-12-11",
    pollEarlyMs: 3000, windowMs: 10000, intervalMs: 150,
    maxAttemptsPerRound: 8, maxBookings: 1,
    slots: ["18:00", "19:00"], courts: [], dryRun: true,
    rng: () => 0.5, ...over,
  };
}

test("runWatch：首轮下单成功即停并立刻邀请", async () => {
  const clock = makeClock(RELEASE - 3000);
  const calls = { book: 0, invite: 0 };
  const adapter = {
    serverOffsetMs: async () => 0,
    login: async () => {},
    listOptions: async () => [mkCand("10号场", "18:00", "19:00"), mkCand("8号场", "18:00", "19:00")],
    book: async () => { calls.book++; return { ok: true, orderId: "ORD1" }; },
    invite: async (orderId) => { calls.invite++; return { ok: true }; },
  };
  const r = await E.runWatch({ cfg: baseCfg(), adapter, clock });
  assert.equal(r.results.length, 1);
  assert.equal(r.results[0].orderId, "ORD1");
  assert.equal(r.attempts, 1);
  assert.equal(calls.book, 1);
  assert.equal(calls.invite, 1);
  assert.equal(r.stoppedReason, "booked");
  assert.equal(r.results[0].inviteOk, true);
});

test("runWatch：同一起始时间只约一片（先失败后成功）", async () => {
  const clock = makeClock(RELEASE - 1000);
  const booked = [];
  const adapter = {
    serverOffsetMs: async () => 0,
    login: async () => {},
    listOptions: async () => [mkCand("10号场", "18:00", "19:00"), mkCand("8号场", "18:00", "19:00")],
    book: async (c) => {
      booked.push(c.courtName);
      return c.courtName === "10号场" ? { ok: false, message: "冲突" } : { ok: true, orderId: "ORD2" };
    },
    invite: async () => ({ ok: true }),
  };
  const r = await E.runWatch({ cfg: baseCfg(), adapter, clock });
  assert.deepEqual(booked, ["10号场", "8号场"]);
  assert.equal(r.results[0].court, "8号场");
});

test("runWatch：date_not_open 中止本轮而不是中止 watch", async () => {
  const clock = makeClock(RELEASE);
  let rounds = 0;
  let bookCalls = 0;
  const adapter = {
    serverOffsetMs: async () => 0,
    login: async () => {},
    listOptions: async () => { rounds++; return [mkCand("10号场", "18:00", "19:00"), mkCand("8号场", "19:00", "20:00")]; },
    book: async () => { bookCalls++; return { ok: false, dateNotOpen: true, message: "放号未开始" }; },
    invite: async () => ({ ok: true }),
  };
  const r = await E.runWatch({ cfg: baseCfg(), adapter, clock });
  assert.equal(r.stoppedReason, "window_closed");
  assert.equal(bookCalls, r.attempts, "每轮只该在第一个候选上被 date_not_open 打断");
  assert.ok(rounds > 1);
});

test("runWatch：5xx/异常不提前放弃，跑满 10 秒窗口", async () => {
  const clock = makeClock(RELEASE);
  let bookCalls = 0;
  const adapter = {
    serverOffsetMs: async () => 0,
    login: async () => {},
    listOptions: async () => [mkCand("10号场", "18:00", "19:00"), mkCand("8号场", "19:00", "20:00")],
    book: async () => { bookCalls++; return { ok: false, message: "HTTP 500" }; },
    invite: async () => ({ ok: true }),
  };
  const r = await E.runWatch({ cfg: baseCfg(), adapter, clock });
  assert.equal(r.stoppedReason, "window_closed");
  assert.ok(bookCalls >= 40, "窗口内应反复尝试，实际 book 调用 " + bookCalls);
  assert.ok(r.attempts >= 20);
});

test("runWatch：token 401 立刻停止", async () => {
  const clock = makeClock(RELEASE - 1000);
  const err = Object.assign(new Error("token expired"), { status: 401 });
  const adapter = {
    serverOffsetMs: async () => 0,
    login: async () => { throw err; },
    listOptions: async () => [],
    book: async () => ({ ok: true }),
    invite: async () => ({ ok: true }),
  };
  const r = await E.runWatch({ cfg: baseCfg(), adapter, clock });
  assert.equal(r.stoppedReason, "token_expired");
  assert.equal(r.results.length, 0);
});

test("runWatch：20:00 窗口过后不再发写请求（重开页面场景）", async () => {
  const clock = makeClock(RELEASE + 20000); // 放号窗口已过
  let bookCalls = 0;
  const adapter = {
    serverOffsetMs: async () => 0,
    login: async () => {},
    listOptions: async () => [mkCand("10号场", "18:00", "19:00")],
    book: async () => { bookCalls++; return { ok: true, orderId: "X" }; },
    invite: async () => ({ ok: true }),
  };
  const r = await E.runWatch({ cfg: baseCfg(), adapter, clock });
  assert.equal(r.stoppedReason, "window_closed");
  assert.equal(r.results.length, 0);
  assert.ok(clock.sleeps.every((ms) => ms <= 1000), "窗口已过不应再有长睡眠: " + clock.sleeps.join(","));
});

test("runWatch：提前轮询阶段不睡过放号瞬间", async () => {
  const clock = makeClock(RELEASE - 4000);
  const adapter = {
    serverOffsetMs: async () => 0,
    login: async () => {},
    listOptions: async () => [mkCand("10号场", "18:00", "19:00")],
    book: async () => ({ ok: false, message: "放号未开始" }),
    invite: async () => ({ ok: true }),
  };
  await E.runWatch({ cfg: baseCfg(), adapter, clock });
  assert.ok(clock.sleeps.length > 0);
  assert.ok(clock.now() >= RELEASE, "应在 20:00 之后结束");
});

// ---------- Task 3: 页面静态安全断言 ----------
function readBook() { return fs.readFileSync(BOOK, "utf8"); }

test("页面不得使用 localStorage / cookie", () => {
  const html = readBook();
  assert.equal(/localStorage/.test(html), false);
  assert.equal(/document\.cookie/.test(html), false);
});

test("页面零外链：无外部 src/href，唯一 URL 是接口 BASE", () => {
  const html = readBook();
  assert.equal(/(?:src|href)\s*=\s*["']https?:/i.test(html), false);
  const urls = html.match(/https?:\/\/[^\s"'\`<>)]+/g) || [];
  assert.ok(urls.length >= 1, "至少应有接口 BASE");
  for (const u of urls) assert.ok(u.startsWith("https://sportmeta.hdu.edu.cn/book"), "出现外部 URL: " + u);
});

test("页面必备元素 id 齐全", () => {
  const html = readBook();
  for (const id of ["statusBar", "targetInfo", "logPanel", "resultCard", "btnCheck", "btnArm", "btnStop", "tokenBox"]) {
    assert.ok(html.includes('id="' + id + '"'), "缺少 #" + id);
  }
});

test("页面默认 dryRun=true（硬编码安全默认）", () => {
  assert.ok(/dryRun:\s*true/.test(readBook()));
});

test("页面内联脚本语法可解析（node --check）", () => {
  const html = readBook();
  const scripts = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map((m) => m[1]);
  assert.ok(scripts.length >= 2, "应有引擎与 UI 两段内联脚本，实际 " + scripts.length);
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "hdu-book-"));
  scripts.forEach((code, i) => {
    const file = path.join(dir, "script-" + i + ".js");
    fs.writeFileSync(file, code);
    const r = spawnSync(process.execPath, ["--check", file], { encoding: "utf8" });
    assert.equal(r.status, 0, "内联脚本 " + i + " 语法错误: " + r.stderr);
  });
});

test("runWatch：STOP 中止后立刻返回 stopped", async () => {
  const clock = makeClock(RELEASE - 1000);
  const adapter = {
    serverOffsetMs: async () => 0,
    login: async () => {},
    listOptions: async () => [mkCand("10号场", "18:00", "19:00")],
    book: async () => { throw Object.assign(new Error("已停止"), { aborted: true }); },
    invite: async () => ({ ok: true }),
  };
  const r = await E.runWatch({ cfg: baseCfg(), adapter, clock });
  assert.equal(r.stoppedReason, "stopped");
});
