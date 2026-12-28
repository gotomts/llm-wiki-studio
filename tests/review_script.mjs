// Deterministic checks of the review page script and the review frame bridge.
// Run by tests/test_questions.py:
//   node review_script.mjs <review.js> <bridge.js> <nonce> <message max> <context max>
// Both scripts run in their own VM context against fake windows and a fake clock.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";

const [reviewPath, bridgePath, NONCE, MESSAGE_MAX, CONTEXT_MAX] = process.argv.slice(2);
const reviewJs = readFileSync(reviewPath, "utf8");
const bridgeJs = readFileSync(bridgePath, "utf8");
const REQUEST = "studio-review-snapshot-request";
const SNAPSHOT = "studio-review-snapshot";
const WAIT = 3000;
const plain = (value) => JSON.parse(JSON.stringify(value));

function fakeClock() {
  let now = 0;
  const timers = [];
  return {
    setTimeout(fn, ms) {
      const timer = { fn, at: now + ms, live: true };
      timers.push(timer);
      return timer;
    },
    clearTimeout(timer) {
      if (timer) timer.live = false;
    },
    advance(ms) {
      now += ms;
      for (const timer of timers) {
        if (timer.live && timer.at <= now) {
          timer.live = false;
          timer.fn();
        }
      }
    },
  };
}

function reviewPage(frameWindow) {
  const clock = fakeClock();
  const listeners = [];
  const sent = [];
  const frameWin = frameWindow ?? { postMessage: (msg, origin) => sent.push({ msg, origin }) };
  const fields = {
    rendered: { value: "" },
    area: { value: "Legend" },
    question: { value: "What next?" },
  };
  const form = {
    dataset: {
      reviewNonce: NONCE,
      snapshotMax: MESSAGE_MAX,
      contextMax: CONTEXT_MAX,
      snapshotWait: String(WAIT),
    },
    elements: { namedItem: (name) => fields[name] ?? null },
    submitted: 0,
    submit() {
      this.submitted += 1;
    },
    handlers: [],
    addEventListener(type, fn) {
      if (type === "submit") this.handlers.push(fn);
    },
  };
  const frame = { contentWindow: frameWin };
  const problem = { hidden: true, textContent: "", dataset: { message: "Could not read" } };
  const window = {
    addEventListener(type, fn) {
      if (type === "message") listeners.push(fn);
    },
  };
  const document = {
    querySelector: (selector) =>
      selector.startsWith("form") ? form : selector.startsWith("iframe") ? frame : null,
    getElementById: (id) => (id === "ask-snapshot-problem" ? problem : null),
  };
  vm.runInNewContext(reviewJs, {
    window,
    document,
    setTimeout: clock.setTimeout,
    clearTimeout: clock.clearTimeout,
  });
  return {
    clock,
    sent,
    fields,
    form,
    problem,
    frameWin,
    submit() {
      let prevented = false;
      for (const handler of form.handlers) handler({ preventDefault: () => (prevented = true) });
      return prevented;
    },
    deliver(data, source = frameWin) {
      for (const listener of listeners) listener({ data, source });
    },
  };
}

function reviewFrame(innerText, parentWindow) {
  const listeners = [];
  const parentWin = parentWindow ?? {
    posted: [],
    postMessage(msg, origin) {
      this.posted.push({ msg, origin });
    },
  };
  const window = {
    parent: parentWin,
    addEventListener(type, fn) {
      if (type === "message") listeners.push(fn);
    },
  };
  vm.runInNewContext(bridgeJs, { window, document: { body: { innerText } } });
  return {
    parentWin,
    deliver(data, source = parentWin) {
      for (const listener of listeners) listener({ data, source });
    },
  };
}

const valid = (text = "Next") => ({ type: SNAPSHOT, nonce: NONCE, text });
const checks = [];
const check = (name, fn) => checks.push([name, fn]);

check("a submission waits for a fresh snapshot, then sends it", () => {
  const page = reviewPage();
  assert.equal(page.submit(), true);
  assert.equal(page.form.submitted, 0);
  assert.deepEqual(plain(page.sent), [{ msg: { type: REQUEST, nonce: NONCE }, origin: "*" }]);
  page.deliver(valid("  Next:\n restage \t both builds "));
  assert.equal(page.fields.rendered.value, "Next: restage both builds");
  assert.equal(page.form.submitted, 1);
  page.clock.advance(WAIT * 2);
  assert.equal(page.problem.hidden, true);
});

const ignored = {
  "another window": [valid(), {}],
  "a wrong nonce": [{ ...valid(), nonce: "f".repeat(32) }],
  "a wrong type": [{ ...valid(), type: REQUEST }],
  "an extra key": [{ ...valid(), extra: 1 }],
  "no text": [{ type: SNAPSHOT, nonce: NONCE }],
  "non-string text": [{ ...valid(), text: 42 }],
  "an oversized text": [valid("x".repeat(Number(MESSAGE_MAX) + 1))],
  null: [null],
  "an array": [[SNAPSHOT, NONCE, "Next"]],
  "a string": [`${SNAPSHOT} ${NONCE} Next`],
};
for (const [name, [data, source]] of Object.entries(ignored)) {
  check(`a message with ${name} is ignored, and the wait times out keeping the input`, () => {
    const page = reviewPage();
    page.submit();
    page.deliver(data, source ?? page.frameWin);
    assert.equal(page.form.submitted, 0);
    assert.equal(page.fields.rendered.value, "");
    page.clock.advance(WAIT);
    assert.equal(page.problem.hidden, false);
    assert.equal(page.problem.textContent, "Could not read");
    assert.equal(page.form.submitted, 0);
    assert.equal(page.fields.area.value, "Legend");
    assert.equal(page.fields.question.value, "What next?");
  });
}

for (const [name, text] of [["an empty", ""], ["a whitespace-only", "  \n\t \u00a0 "]]) {
  check(`${name} snapshot is unavailable: nothing is sent and the input is kept`, () => {
    const page = reviewPage();
    page.submit();
    page.deliver(valid(text));
    assert.equal(page.form.submitted, 0);
    assert.equal(page.problem.hidden, false);
    assert.equal(page.problem.textContent, "Could not read");
    assert.equal(page.fields.rendered.value, "");
    assert.equal(page.fields.area.value, "Legend");
    assert.equal(page.fields.question.value, "What next?");
    page.clock.advance(WAIT * 2);
    assert.equal(page.form.submitted, 0);
    page.submit(); // the Artifact has drawn by now: the next attempt goes through
    assert.equal(page.problem.hidden, true);
    page.deliver(valid("Next: restage"));
    assert.equal(page.form.submitted, 1);
    assert.equal(page.fields.rendered.value, "Next: restage");
  });
}

check("an unrequested or late snapshot submits nothing", () => {
  const page = reviewPage();
  page.deliver(valid());
  assert.equal(page.form.submitted, 0);
  page.submit();
  page.clock.advance(WAIT);
  page.deliver(valid());
  assert.equal(page.form.submitted, 0);
});

check("after a timeout the owner can send again", () => {
  const page = reviewPage();
  page.submit();
  page.clock.advance(WAIT);
  assert.equal(page.problem.hidden, false);
  page.submit();
  assert.equal(page.problem.hidden, true);
  assert.equal(page.sent.length, 2);
  page.deliver(valid("Again"));
  assert.equal(page.form.submitted, 1);
  assert.equal(page.fields.rendered.value, "Again");
});

check("a second submission while waiting asks only once", () => {
  const page = reviewPage();
  assert.equal(page.submit(), true);
  assert.equal(page.submit(), true);
  assert.equal(page.sent.length, 1);
});

check("the sent context is capped", () => {
  const page = reviewPage();
  page.submit();
  page.deliver(valid("ab ".repeat(Number(CONTEXT_MAX))));
  assert.ok(page.fields.rendered.value.length <= Number(CONTEXT_MAX));
});

check("the bridge answers its parent with the displayed text", () => {
  const frame = reviewFrame("Visible text");
  frame.deliver({ type: REQUEST, nonce: NONCE });
  assert.deepEqual(plain(frame.parentWin.posted), [
    { msg: { type: SNAPSHOT, nonce: NONCE, text: "Visible text" }, origin: "*" },
  ]);
});

check("the bridge ignores other windows, nonces and types", () => {
  const frame = reviewFrame("Visible text");
  frame.deliver({ type: REQUEST, nonce: NONCE }, {});
  frame.deliver({ type: REQUEST, nonce: "f".repeat(32) });
  frame.deliver({ type: SNAPSHOT, nonce: NONCE });
  frame.deliver(null);
  assert.equal(frame.parentWin.posted.length, 0);
});

check("the bridge bounds what it sends", () => {
  const frame = reviewFrame("x".repeat(Number(MESSAGE_MAX) + 10));
  frame.deliver({ type: REQUEST, nonce: NONCE });
  assert.equal(frame.parentWin.posted[0].msg.text.length, Number(MESSAGE_MAX));
});

check("page and bridge together submit the rendered text", () => {
  let page;
  let frame;
  const parentWin = { postMessage: (msg) => page.deliver(msg, frameWin) };
  const frameWin = { postMessage: (msg) => frame.deliver(msg, parentWin) };
  frame = reviewFrame("Next:\n restage both builds", parentWin);
  page = reviewPage(frameWin);
  page.submit();
  assert.equal(page.form.submitted, 1);
  assert.equal(page.fields.rendered.value, "Next: restage both builds");
});

for (const [name, fn] of checks) {
  try {
    fn();
  } catch (error) {
    console.error(`FAILED: ${name}\n${error.stack}`);
    process.exit(1);
  }
}
console.log(`all review script checks passed (${checks.length})`);
