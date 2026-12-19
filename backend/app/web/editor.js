// Keep a digest in the result history, never a second copy of the student's code.
export async function sourceDigest(source) {
  try {
    const bytes = new TextEncoder().encode(source);
    const digest = await globalThis.crypto.subtle.digest("SHA-256", bytes);
    return Array.from(new Uint8Array(digest), byte => byte.toString(16).padStart(2, "0")).join("");
  } catch {
    // HTTP deployments may lack Web Crypto. The active submission still has its source in memory.
    return undefined;
  }
}

export async function matchesAttempt(source, attempt) {
  if (attempt.submittedSource !== undefined) return attempt.submittedSource === source;
  return Boolean(attempt.digest) && (await sourceDigest(source)) === attempt.digest;
}

export function lineRange(source, number) {
  if (!Number.isInteger(number) || number < 1) return null;
  let start = 0;
  for (let line = 1; line < number; line++) {
    const newline = source.indexOf("\n", start);
    if (newline === -1) return null;
    start = newline + 1;
  }
  const end = source.indexOf("\n", start);
  return [start, end === -1 ? source.length : end];
}

export function applyEditorEdit(field, replacement, start, end, selectionStart, selectionEnd = selectionStart) {
  const original = field.value;
  if (field.maxLength >= 0 && original.length - (end - start) + replacement.length > field.maxLength) return;
  if (original.slice(start, end) === replacement) return;
  field.focus();
  field.setSelectionRange(start, end);
  // Native insertText participates in the browser's undo history and emits input.
  try {
    field.ownerDocument.execCommand?.("insertText", false, replacement);
  } catch {
    // The command is deprecated and may be blocked. Check the result before retrying.
  }
  if (field.value === original) {
    field.setRangeText(replacement, start, end, "end");
    field.dispatchEvent(new Event("input", { bubbles: true }));
  }
  field.setSelectionRange(selectionStart, selectionEnd);
}
