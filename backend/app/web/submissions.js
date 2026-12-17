const historyKey = "proj56:attempts:v1";
const limitPerLab = 4;
const limitTotal = 24;
const sizeLimit = 800_000;

let attempts = [];
try {
  const saved = JSON.parse(localStorage.getItem(historyKey) || "[]");
  if (Array.isArray(saved)) {
    attempts = saved.filter(item => item?.data?.submission_id && typeof item.studentId === "string");
  }
} catch (_) {
  // Keep the current session usable when browser storage is unavailable.
}

export function listAttempts(problemId, studentId) {
  return attempts.filter(item => item.data.problem_id === problemId && item.studentId === studentId);
}

function compactTrace(trace, hintIds = []) {
  const events = trace.timeline || [];
  const ids = new Set([
    ...hintIds,
    ...(trace.grading_checks || []).flatMap(check => check.evidence_ids || []),
  ]);
  const preview = new Set([...events.slice(0, 12), ...events.slice(-12)].map(event => event.id));
  const timeline = events.filter(event => ids.has(event.id) || preview.has(event.id));
  return {
    main_pid: trace.main_pid,
    timeline,
    key_events_preview: (trace.key_events_preview || []).slice(0, 12),
    timeline_truncated: trace.timeline_truncated || timeline.length < events.length,
    truncated: trace.truncated,
    grading_checks: trace.grading_checks,
    diagnostic: trace.diagnostic,
  };
}

function compactResult(data) {
  const trace = data.trace_summary || {};
  const ids = Object.values(data.ai_feedback?.evidence_ids || {}).flat();
  const output = item => ({
    stdout: (item.stdout || "").slice(0, 2500),
    stderr: (item.stderr || "").slice(0, 2500),
    compile_output: (item.compile_output || "").slice(0, 2500),
  });
  return {
    submission_id: data.submission_id,
    problem_id: data.problem_id,
    status: data.status,
    passed: data.passed,
    ...output(data),
    ai_feedback: data.ai_feedback,
    trace_summary: {
      ...compactTrace(trace, ids),
      primary_case: trace.primary_case,
      case_total: trace.case_total,
      case_results: trace.case_results?.map(item => ({
        id: item.id,
        title: item.title,
        status: item.status,
        ...output(item),
        trace_summary: compactTrace(item.trace_summary || {}, item.id === trace.primary_case ? ids : []),
      })),
    },
  };
}

export function saveAttempt(data, studentId, prediction, createdAt = new Date().toISOString()) {
  const saved = { studentId, prediction: prediction.slice(0, 1600), createdAt, data: compactResult(data) };
  attempts = [saved, ...attempts.filter(item =>
    item.studentId !== studentId || item.data.problem_id !== data.problem_id ||
    item.data.submission_id !== data.submission_id)];
  let matches = 0;
  attempts = attempts.filter(item => {
    if (item.data.problem_id !== data.problem_id || item.studentId !== studentId) return true;
    return ++matches <= limitPerLab;
  }).slice(0, limitTotal);
  try {
    let serialized = JSON.stringify(attempts);
    while (serialized.length > sizeLimit && attempts.length > 1) {
      attempts.pop();
      serialized = JSON.stringify(attempts);
    }
    localStorage.setItem(historyKey, serialized);
  } catch (_) {
    // Recent results remain available until reload if persistence fails.
  }
  return saved;
}

export async function* submissionEvents(payload) {
  const response = await fetch("/api/submissions/stream", {
    method: "POST",
    headers: { "Content-Type": "application/json", Accept: "application/x-ndjson" },
    body: JSON.stringify(payload),
  });
  if (!response.ok) {
    if (response.status === 429) throw new Error("提交过于频繁或评测队列已满，请稍后重试。");
    if (response.status === 422) throw new Error("请输入有效的实验代码。");
    throw new Error("评测服务请求失败，请重试。");
  }
  if (!response.body) throw new Error("浏览器无法读取评测进度。");

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let pending = "";
  try {
    while (true) {
      const { done, value } = await reader.read();
      pending += decoder.decode(value, { stream: !done });
      if (done) {
        if (pending.trim()) yield JSON.parse(pending);
        break;
      }
      const lines = pending.split("\n");
      pending = lines.pop();
      for (const line of lines) {
        if (line.trim()) yield JSON.parse(line);
      }
    }
  } finally {
    try { await reader.cancel(); } catch (_) { /* Network stream closed. */ }
    reader.releaseLock();
  }
}
