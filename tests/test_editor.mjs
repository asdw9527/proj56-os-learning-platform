// Run with Node.js 22+ using node --test tests/test_editor.mjs
import test from "node:test";
import assert from "node:assert/strict";
import { applyEditorEdit, lineRange, matchesAttempt, sourceDigest } from "../backend/app/web/editor.js";
import { saveAttempt, listAttempts } from "../backend/app/web/submissions.js";

test("line selection uses textarea indices and rejects missing positions", () => {
  const source = "/* 😀 */\n\nint n;\n";
  assert.deepEqual(lineRange(source, 1), [0, 8]);
  assert.deepEqual(lineRange(source, 2), [9, 9]);
  assert.deepEqual(lineRange(source, 3), [10, 16]);
  assert.deepEqual(lineRange(source, 4), [17, 17]);
  for (const number of [0, -1, 5, null, 1.2]) assert.equal(lineRange(source, number), null);
});

test("a diagnosis must refer to this exact source, including historical results", async () => {
  const submittedSource = "int a;\nint b;";
  const different = "int a;\nint c;";
  const digest = await sourceDigest(submittedSource);
  assert.ok(digest);
  assert.equal(await matchesAttempt(submittedSource, { submittedSource }), true);
  assert.equal(await matchesAttempt(different, { submittedSource }), false);
  assert.equal(await matchesAttempt(submittedSource, {}), false);
  const data = { problem_id: "lab", submission_id: 1, trace_summary: {} };
  saveAttempt({ data, digest, submittedSource, prediction: "" }, "demo");
  const [saved] = listAttempts("lab", "demo");
  assert.ok(!Object.hasOwn(saved, "submittedSource"));
  assert.equal(await matchesAttempt(submittedSource, saved), true);
  assert.equal(await matchesAttempt(different, saved), false);
});

function textarea() {
  return {
    value: "ab", maxLength: 8, ownerDocument: {}, changes: 0,
    focus() {},
    setSelectionRange(start, end) { this.range = [start, end]; },
    setRangeText(text, start, end) { this.value = this.value.slice(0, start) + text + this.value.slice(end); },
    dispatchEvent(event) { if (event.type === "input") this.changes++; },
  };
}

test("insertText is preferred and no fallback duplicates a native edit", () => {
  const field = textarea();
  const commands = [];
  field.ownerDocument.execCommand = (name, _ui, text) => {
    commands.push(name);
    field.setRangeText(text, ...field.range);
    field.dispatchEvent(new Event("input"));
    return true;
  };
  applyEditorEdit(field, "\n    ", 1, 1, 6);
  assert.deepEqual(commands, ["insertText"]);
  assert.equal(field.value, "a\n    b");
  assert.equal(field.changes, 1);
  assert.deepEqual(field.range, [6, 6]);
});

test("missing, rejected and blocked commands fall back once and respect maxlength", () => {
  for (const command of [undefined, () => false, () => { throw new Error("blocked"); }]) {
    const field = textarea();
    field.ownerDocument.execCommand = command;
    applyEditorEdit(field, "    ", 0, 0, 4);
    applyEditorEdit(field, "    ", 4, 4, 8);
    assert.equal(field.value, "    ab");
    assert.equal(field.changes, 1);
    assert.deepEqual(field.range, [4, 4]);
  }
});
