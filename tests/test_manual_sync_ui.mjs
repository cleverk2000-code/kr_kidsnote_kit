import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import vm from "node:vm";

const root = new URL("../custom_components/kr_kidsnote_kit/", import.meta.url);
const html = fs.readFileSync(new URL("frontend/index.html", root), "utf8");
const source = fs.readFileSync(new URL("frontend/assets/viewer.js", root), "utf8");
const start = source.indexOf("function manualBackupReadiness(");
const end = source.search(/^\/\/ -+ Settings modal$/m);
assert.ok(start >= 0 && end > start);

let clock = Date.parse("2026-12-18T19:30:00+09:00");
const good = Object.freeze({
  can_trigger: true,
  running: false,
  cooldown_until: 0,
  next_run: (clock + 7 * 24 * 60 * 60 * 1000) / 1000,
  status: { state: "success", last_success_at: "2026-12-18T19:15:00+09:00", finished_at: "2026-12-18T19:15:00+09:00" },
});

function harness(startInfo = good) {
  const button = { hidden: true, disabled: true, classList: { toggle() {} } };
  const group = { hidden: true };
  let live = startInfo;
  const calls = { get: [], post: [], toast: [], render: 0 };
  let finishPost;
  class Clock extends Date {
    static now() { return clock; }
  }
  const ctx = vm.createContext({
    Date: Clock,
    document: { querySelector(sel) { return { "#backup-now": button, "#backup-setting": group }[sel]; } },
    manualBackupRequest: false, manualBackupPending: null,
    MANUAL_BACKUP_GAP_MS: 900000, BACKUP_PENDING_STATUS_TIMEOUT_MS: 60000,
    lastBackupInfo: null, backupWasRunning: false, backupPollTimer: null,
    updateFilesButton() {}, setStatus() {}, clearTimeout() {}, setTimeout() { return 1; },
    showToast(message) { calls.toast.push(message); }, render() { calls.render++; },
    async get(endpoint) { calls.get.push(endpoint); return live; },
    post(endpoint, payload) {
      calls.post.push([endpoint, Object.keys(payload)]);
      return new Promise(resolve => { finishPost = resolve; });
    },
  });
  vm.runInContext(source.slice(start, end), ctx);
  ctx.updateBackupButton(startInfo);
  return {
    ctx, button, group, calls,
    setLive(next) { live = next; },
    resolvePost(response) { finishPost(response); },
  };
}

test("a single protected action appears in the archive toolbar and shares the existing endpoint", () => {
  assert.equal([...html.matchAll(/id="backup-now"/g)].length, 1);
  assert.match(html, /class="masthead-actions"[^>]*>\s*<button[^>]+id="backup-now"[^>]+hidden disabled/);
  assert.equal([...source.matchAll(/post\("backup\/trigger", \{\}\)/g)].length, 1);
  assert.equal([...source.matchAll(/addEventListener\("click", triggerManualBackup\)/g)].length, 1);
});

test("non-admin never sees or can send; initial, running, cooldown and recent states are blocked", async () => {
  const v = harness({ ...good, can_trigger: false });
  assert.equal(v.button.hidden, true);
  await v.ctx.triggerManualBackup();
  assert.equal(v.calls.post.length, 0);
  for (const [info, label] of [
    [{ ...good, status: {} }, "첫 백업 대기 중"],
    [{ ...good, running: true }, "동기화 중..."],
    [{ ...good, cooldown_until: clock / 1000 + 13 * 3600 }, "서버 대기 중"],
    [{ ...good, status: { ...good.status, finished_at: "2026-12-18T19:29:00+09:00" } }, "동기화 대기 중"],
  ]) {
    v.ctx.updateBackupButton(info);
    assert.equal(v.button.hidden, false);
    assert.equal(v.button.disabled, true);
    assert.equal(v.button.textContent, label);
    await v.ctx.triggerManualBackup();
  }
  assert.equal(v.calls.post.length, 0);
  v.ctx.updateBackupButton(good); // 15 minutes exactly, even with a 168h automatic schedule.
  assert.equal(v.button.disabled, false);
  assert.equal(v.button.textContent, "지금 동기화");
});

test("accepted manual server backup is submitted once and does not claim completion on old status", async () => {
  const v = harness();
  const first = v.ctx.triggerManualBackup();
  assert.equal(v.button.disabled, true);
  await v.ctx.triggerManualBackup();
  assert.deepEqual(v.calls.post, [["backup/trigger", []]]);
  v.resolvePost({ ok: true, data: { accepted: true, message: "동기화를 시작합니다." } });
  await first;
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(v.calls.get, ["backup/status"]);
  assert.equal(v.button.disabled, true);
  assert.equal(v.button.textContent, "요청 중...");
  assert.equal(v.calls.render, 0);
  await v.ctx.triggerManualBackup();
  assert.equal(v.calls.post.length, 1);
  v.setLive({ ...good, running: true });
  await v.ctx.pollBackupStatus();
  assert.equal(v.button.textContent, "동기화 중...");
  v.setLive({ ...good, status: { ...good.status, state: "success", finished_at: new Date(clock).toISOString() } });
  await v.ctx.pollBackupStatus();
  assert.equal(v.calls.render, 1);
  assert.equal(v.button.disabled, true); // newly finished: preserve the 15-minute gap
  assert.match(v.calls.toast.at(-1), /완료/);
});
