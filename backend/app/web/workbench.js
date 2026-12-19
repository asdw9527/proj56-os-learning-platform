import { initTeacher } from "./teacher.js";
import { processDemos } from "./demos.js";
import { listAttempts, saveAttempt, submissionEvents } from "./submissions.js";
import { diagnosticLabel, feedbackSource } from "./diagnostics.js";
import { applyEditorEdit, lineRange, matchesAttempt, sourceDigest } from "./editor.js";

const byId = id => document.getElementById(id);
const statusLabels = {
  PASSED: "通过", FAILED: "未通过", COMPILE_ERROR: "编译失败",
  TIMEOUT: "运行超时", RUNTIME_ERROR: "运行失败",
  SANDBOX_ERROR: "沙箱异常", TRACE_ERROR: "轨迹不可用"
};
const outcomes = { passed: "通过", failed: "未通过", unavailable: "无法判定" };
const eventLabels = {
  spawn: "创建进程", write: "写入", exit: "退出", reap: "回收",
  exec: "加载程序", thread: "创建线程", io: "I/O", error: "调用失败",
  blocked: "等待", signal: "信号"
};
const importantIo = new Set([
  "open", "openat", "openat2", "pipe", "pipe2", "lseek", "read", "readv",
  "pread64", "write", "writev", "pwrite64", "close", "dup", "dup2", "dup3",
  "mmap", "mmap2", "munmap", "msync",
]);

function el(tag, value, className) {
  const node = document.createElement(tag);
  if (value !== undefined) node.textContent = value;
  if (className) node.className = className;
  return node;
}

function button(label, action, className) {
  const node = el("button", label, className);
  node.type = "button";
  node.addEventListener("click", action);
  return node;
}

function textList(id, items) {
  byId(id).replaceChildren(...items.map(item => el("li", item)));
}

function appendOutput(parent, title, content) {
  if (!content) return;
  parent.append(el("h3", title), el("pre", content));
}

function timelineView(trace, focusEvent) {
  const view = el("div");
  const lanes = el("div");
  const events = trace.timeline || [];
  const truncated = trace.timeline_truncated || trace.truncated;
  if (!events.length) {
    const legacy = trace.key_events_preview || [];
    view.append(legacy.length ? el("pre", legacy.join("\n")) : el("p", "没有可用的关键事件。", "muted"));
    if (truncated) view.append(el("p", "轨迹达到长度上限，当前展示已保留的事件。", "muted trace-notice"));
    return view;
  }

  const createLanes = items => {
    const lanePids = [...new Set([trace.main_pid, ...items.map(event => event.pid)].filter(Boolean))];
    const scroll = el("div", undefined, "timeline-scroll");
    const grid = el("div", undefined, "timeline-grid");
    grid.style.gridTemplateColumns = "82px repeat(" + items.length + ", 90px)";
    const readout = el("div", "选择一个事件查看系统调用参数与返回值。", "timeline-detail");
    const controls = [];
    lanePids.forEach((pid, index) => {
      const label = el("div", pid === trace.main_pid ? "主进程 PID " + pid : "PID " + pid, "timeline-axis");
      label.style.gridArea = (index + 1) + " / 1";
      const track = el("div", undefined, "timeline-track");
      track.style.gridArea = (index + 1) + " / 2 / span 1 / -1";
      grid.append(label, track);
    });
    items.forEach((event, index) => {
      const label = eventLabels[event.kind] || event.syscall;
      const control = button("", () => {
        controls.forEach(c => c.setAttribute("aria-pressed", String(c === control)));
        const call = (event.syscall || "") + (event.args ? "(" + event.args + ")" : "") +
          (event.result ? " = " + event.result : "");
        readout.replaceChildren(el("h3", label + " · PID " + event.pid), el("p", event.detail || ""),
          el("pre", call), el("small", event.timestamp || "", "muted"));
      }, "timeline-event");
      control.dataset.kind = event.kind;
      control.dataset.eventId = event.id;
      control.style.gridArea = (lanePids.indexOf(event.pid) + 1) + " / " + (index + 2);
      control.setAttribute("aria-pressed", "false");
      control.setAttribute("aria-label", label + " " + event.syscall + " PID " + event.pid);
      control.append(el("span", label), el("small", event.syscall));
      controls.push(control);
      grid.append(control);
    });
    scroll.append(grid);
    lanes.replaceChildren(scroll, readout);
    const focused = controls.find(c => c.dataset.eventId === focusEvent);
    if (focused) {
      focused.click();
      requestAnimationFrame(() => {
        focused.focus({ preventScroll: true });
        focused.scrollIntoView({ block: "nearest", inline: "nearest" });
      });
    }
  };

  const focusKinds = new Set(["spawn", "write", "exit", "reap", "thread", "signal", "error", "blocked"]);
  const highlights = events.filter(event => focusKinds.has(event.kind) ||
    (event.kind === "io" && importantIo.has(event.syscall)));
  createLanes(focusEvent || !highlights.length ? events : highlights);
  if (highlights.length && highlights.length !== events.length) {
    let showAll = Boolean(focusEvent);
    const toggle = button(showAll ? "只看关键事件" : "查看全部已采集事件", () => {
      showAll = !showAll;
      createLanes(showAll ? events : highlights);
      toggle.textContent = showAll ? "只看关键事件" : "查看全部已采集事件";
    }, "text-button");
    view.append(toggle);
  }
  view.append(lanes);
  if (truncated) {
    view.append(el("p", "轨迹达到长度上限，当前展示已保留的事件。", "muted trace-notice"));
  }
  return view;
}

function evidenceLinks(trace, ids, onSelect) {
  if (!Array.isArray(ids) || !ids.length) return null;
  const events = new Map((trace.timeline || []).map(event => [event.id, event]));
  const links = el("small");
  for (const id of new Set(ids)) {
    const event = events.get(id);
    if (!event) continue;
    const label = eventLabels[event.kind] || event.syscall;
    const target = event.child_pid ? "子进程 " + event.child_pid : "PID " + event.pid;
    const link = button(label + " · " + target, () => onSelect(id), "text-button");
    link.setAttribute("aria-label", "查看" + label + "轨迹 · " + target);
    links.append(link, " ");
  }
  return links.childElementCount ? links : null;
}

function casesFor(data) {
  const overall = data.trace_summary || {};
  return overall.case_results?.length ? overall.case_results : [{
    ...data, id: "basic", title: "基础用例", trace_summary: overall,
  }];
}

function renderResult(data, container, { prediction, previous, feedbackPending = false, onLine } = {}) {
  const overall = data.trace_summary || {};
  const cases = casesFor(data);
  const header = el("div", undefined, "result-header");
  const grade = el("h3", statusLabels[data.status] || data.status,
    data.passed ? "status-passed" : "status-failed");
  header.append(grade, el("small", "提交 #" + data.submission_id + " · " +
    cases.filter(item => item.status === "PASSED").length + "/" + (overall.case_total || cases.length) + " 用例通过"));
  const predictionCard = prediction?.trim() ? el("details", undefined, "attempt-notes") : null;
  if (predictionCard) predictionCard.append(el("summary", "本次运行前的预测"), el("p", prediction));
  const picker = el("label", "测试用例", "case-picker");
  const select = el("select");
  select.setAttribute("aria-label", "测试用例");
  cases.forEach(item => {
    const option = el("option", item.title + " · " + (statusLabels[item.status] || item.status));
    option.value = item.id;
    select.append(option);
  });
  select.value = overall.primary_case || cases[0].id;
  picker.append(select);
  const tabBar = el("div", undefined, "tabs");
  tabBar.setAttribute("role", "tablist");
  const content = el("section", undefined, "result-section");
  content.setAttribute("role", "tabpanel");
  const labels = ["测试结果", "运行轨迹", "排查提示"];
  if (previous) labels.push("与上次对照");
  let active = 0;
  let evidenceId;
  let previousEvidence = null;
  const tabs = labels.map((label, index) => {
    const item = button(label, () => changeTab(index));
    item.setAttribute("role", "tab");
    tabBar.append(item);
    return item;
  });

  function changeTab(index, target) {
    active = index;
    evidenceId = target;
    paint();
  }

  function paint() {
    tabs.forEach((tab, index) => tab.setAttribute("aria-selected", String(index === active)));
    const item = cases.find(current => current.id === select.value) || cases[0];
    const trace = item.trace_summary || {};
    const checks = trace.grading_checks || [];
    content.replaceChildren();
    if (active === 1) {
      content.append(timelineView(trace, evidenceId));
      return;
    }
    if (active === 3 && previous) {
      const old = casesFor(previous).find(candidate => candidate.id === item.id);
      content.append(el("p",
        "提交 #" + previous.submission_id + " → #" + data.submission_id,
        "muted"));
      if (!old) {
        content.append(el("p", "上次提交没有此用例记录。", "muted"));
        return;
      }
      const oldTrace = old.trace_summary || {};
      const oldChecks = new Map((oldTrace.grading_checks || []).map(check => [check.id, check]));
      const newChecks = new Map(checks.map(check => [check.id, check]));
      const compare = el("ul", undefined, "attempt-compare");
      for (const id of new Set([...oldChecks.keys(), ...newChecks.keys()])) {
        const before = oldChecks.get(id);
        const after = newChecks.get(id);
        const row = el("li");
        const status = check => outcomes[check?.outcome] || "无记录";
        const changed = before?.outcome !== after?.outcome;
        if (changed) row.dataset.changed = "true";
        row.append(el("strong", after?.label || before.label));
        row.append(el("span", status(before) + " → " + status(after)));
        const oldLinks = evidenceLinks(oldTrace, before?.evidence_ids, target => {
          previousEvidence = target;
          paint();
        });
        const newLinks = evidenceLinks(trace, after?.evidence_ids, target => changeTab(1, target));
        if (oldLinks) {
          oldLinks.prepend("上次 · ");
          row.append(oldLinks);
        }
        if (newLinks) {
          newLinks.prepend("本次 · ");
          row.append(newLinks);
        }
        compare.append(row);
      }
      content.append(compare);
      if (previousEvidence) content.append(el("h3", "上次运行轨迹"), timelineView(oldTrace, previousEvidence));
      return;
    }
    if (active === 2) {
      const primaryCase = cases.find(current => current.id === overall.primary_case) || cases[0];
      const primaryTrace = primaryCase.trace_summary || {};
      const firstFailed = (primaryTrace.grading_checks || []).find(check => check.outcome === "failed");
      const hints = data.ai_feedback || {};
      const accordion = el("div", undefined, "hints");
      if (feedbackPending) content.append(el("p", "AI 正在补充提示。当前可查看本地规则提示。", "muted"));
      [["现象", "level_1_symptom"], ["原理", "level_2_concept"], ["排查方向", "level_3_direction"]].forEach(([label, key], index) => {
        if (!hints[key]) return;
        const section = el("details");
        section.open = index === 0;
        section.append(el("summary", (index + 1) + " · " + label), el("p", hints[key]));
        const evidence = evidenceLinks(primaryTrace, hints.evidence_ids?.[key], id => {
          select.value = primaryCase.id;
          changeTab(1, id);
        });
        if (evidence) section.append(evidence);
        else if (firstFailed) section.append(button("查看判分依据", () => {
          select.value = primaryCase.id;
          changeTab(0);
        }, "text-button"));
        accordion.append(section);
      });
      if (accordion.childElementCount) {
        const sourceLabel = feedbackSource(hints);
        const caseLabel = "提示基于「" + primaryCase.title + "」";
        content.append(el("p", sourceLabel ? caseLabel + " · " + sourceLabel : caseLabel, "muted"), accordion);
      } else content.append(el("p", "这次提交没有保存提示。", "muted"));
      return;
    }
    if (trace.diagnostic?.code) {
      const { code, tool, line, column } = trace.diagnostic;
      const hasLine = Number.isInteger(line) && line > 0;
      const location = hasLine ? "main.c 第 " + line + " 行" +
        (Number.isInteger(column) && column > 0 ? "第 " + column + " 列" : "") : "";
      const tools = { gcc: "GCC", asan: "AddressSanitizer", ubsan: "UBSan", lsan: "LeakSanitizer", helgrind: "Helgrind" };
      const details = [tools[tool] || tool, diagnosticLabel(code), location].filter(Boolean).join(" · ");
      if (hasLine && onLine) {
        const warning = el("p", "", "muted diagnostic-notice");
        warning.setAttribute("role", "status");
        const diagnostic = button(details, async () => {
          warning.textContent = await onLine(line) || "";
        }, "attempt-diagnostic");
        diagnostic.title = "定位到当前编辑器第 " + line + " 行";
        content.append(diagnostic, warning);
      } else {
        content.append(el("p", details, "attempt-diagnostic"));
      }
    }
    if (!checks.length) content.append(el("p", "本次运行没有进入判分。", "muted"));
    const list = el("ul", undefined, "checks");
    checks.forEach(check => {
      const row = el("li", undefined, "check");
      row.dataset.outcome = check.outcome;
      row.append(el("strong", outcomes[check.outcome] || check.outcome), el("span", check.label));
      if (check.detail) row.append(el("small", check.detail));
      const evidence = evidenceLinks(trace, check.evidence_ids, id => changeTab(1, id));
      if (evidence) row.append(evidence);
      list.append(row);
    });
    content.append(list);
    appendOutput(content, "程序输出", item.stdout);
    appendOutput(content, "运行错误", item.stderr);
    appendOutput(content, "编译信息", item.compile_output);
  }

  select.addEventListener("change", () => {
    previousEvidence = null;
    changeTab(active);
  });
  container.replaceChildren(header, ...(predictionCard ? [predictionCard] : []), picker, tabBar, content);
  paint();
  return {
    setFeedback(feedback, pending = false) {
      const expanded = active === 2 ? [...content.querySelectorAll(".hints details")].map(item => item.open) : [];
      data.ai_feedback = feedback;
      feedbackPending = pending;
      if (active !== 2) return;
      paint();
      [...content.querySelectorAll(".hints details")].forEach((item, index) => {
        if (index < expanded.length) item.open = expanded[index];
      });
    },
  };
}

const codeField = byId("code");
const problemSelect = byId("problemSelect");
let currentProblem;
let problems = [];
let running = false;
let highlightedCode;
let tabMovesFocus = false;
let displayedAttempt;
let resultController;
const tokenPattern = /(\/\*[\s\S]*?(?:\*\/|$)|\/\/[^\n]*)|("(?:\\.|[^"\\\n])*"?|'(?:\\.|[^'\\\n])*'?)|(^[ \t]*#[^\n]*)|\b(\d+(?:\.\d+)?)\b|\b(auto|break|case|char|const|continue|default|do|double|else|enum|extern|float|for|goto|if|int|long|register|return|short|signed|sizeof|static|struct|switch|typedef|union|unsigned|void|volatile|while|NULL)\b/gm;
const tokenClasses = ["comment", "string", "directive", "number", "keyword"];

function syncEditorScroll() {
  byId("highlight").scrollTop = codeField.scrollTop;
  byId("highlight").scrollLeft = codeField.scrollLeft;
  byId("lineNumbers").parentElement.scrollTop = codeField.scrollTop;
}

async function selectEditorLine(line, attempt) {
  const current = codeField.value;
  if (attempt.submittedSource === undefined && !attempt.digest) {
    return "这条历史记录无法核对源码版本。请重新提交后定位。";
  }
  const matches = await matchesAttempt(current, attempt);
  if (displayedAttempt !== attempt.data.submission_id) return;
  if (!matches || current !== codeField.value) {
    return "当前草稿与本次提交的源码不同。请恢复提交时的代码，或重新提交后定位。";
  }
  const range = lineRange(current, line);
  if (!range) return "诊断的行号超出了源码范围，请核对原始报告。";
  codeField.focus();
  codeField.setSelectionRange(...range);
  const lineHeight = parseFloat(getComputedStyle(codeField).lineHeight);
  codeField.scrollTop = (line - 0.5) * lineHeight - codeField.clientHeight / 2;
  codeField.scrollLeft = 0;
  syncEditorScroll();
}

function refreshEditor() {
  const source = codeField.value;
  if (source !== highlightedCode) {
    highlightedCode = source;
    const fragment = document.createDocumentFragment();
    let end = 0;
    for (const match of source.matchAll(tokenPattern)) {
      fragment.append(document.createTextNode(source.slice(end, match.index)));
      const kind = match.slice(1).findIndex(value => value !== undefined);
      fragment.append(el("span", match[0], "syntax-" + tokenClasses[kind]));
      end = match.index + match[0].length;
    }
    fragment.append(document.createTextNode(source.slice(end) + "\n"));
    byId("highlight").replaceChildren(fragment);
    const count = source.split("\n").length;
    byId("lineNumbers").textContent = Array.from({ length: count }, (_, index) => index + 1).join("\n");
    byId("editorPosition").textContent = count + " 行";
  }
  syncEditorScroll();
}

function draftKey(field) {
  return "proj56:" + currentProblem.id + ":" + field;
}

function localDraft(field, fallback) {
  try { return localStorage.getItem(draftKey(field)) ?? fallback; }
  catch (_) { return fallback; }
}

function saveDraft(field, text) {
  if (!currentProblem) return;
  try {
    localStorage.setItem(draftKey(field), text);
    byId("draftState").textContent = "草稿已保存在本机";
  } catch (_) {
    byId("draftState").textContent = "浏览器暂不可保存草稿";
  }
}

function resetResult() {
  const empty = el("div", undefined, "empty-result");
  const symbol = el("span", "›_");
  symbol.setAttribute("aria-hidden", "true");
  empty.append(symbol, el("h3", "等待提交"), el("p", "运行后可以逐项查看用例结果、系统调用轨迹和提示。"));
  byId("studentResult").replaceChildren(empty);
  byId("submissionNotice").hidden = true;
  displayedAttempt = undefined;
  resultController = undefined;
}

const studentId = () => byId("studentId").value.trim() || "anonymous";

function refreshHistory(selected) {
  const entries = listAttempts(currentProblem.id, studentId());
  const select = byId("studentAttempt");
  select.replaceChildren(...entries.map(item => {
    const time = new Date(item.createdAt).toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit" });
    const option = el("option", "#" + item.data.submission_id + " · " +
      (statusLabels[item.data.status] || item.data.status) + " · " + time);
    option.value = String(item.data.submission_id);
    return option;
  }));
  byId("studentHistory").hidden = !entries.length;
  if (selected !== undefined) select.value = String(selected);
  return entries;
}

function showAttempt(item, previous, feedbackPending = false) {
  displayedAttempt = item.data.submission_id;
  resultController = renderResult(item.data, byId("studentResult"), {
    prediction: item.prediction, previous: previous?.data, feedbackPending,
    onLine: line => selectEditorLine(line, item),
  });
}

function restoreRecentAttempt() {
  const [recent, previous] = refreshHistory();
  if (recent) showAttempt(recent, previous);
}

function loadExamples(problem) {
  const process = problem.id === "proc_fork_wait";
  const examples = process ? [
    { title: "正确回收样例", source_code: processDemos.reaped },
    { title: "漏回收样例", source_code: processDemos.unreaped },
  ] : problem.demo_examples || [];
  byId("demoPicker").hidden = !examples.length;
  byId("demoPicker").open = false;
  byId("demoTitle").textContent = process ? "进程题演示样例" : "实验演示样例";
  byId("demoDescription").textContent = process
    ? "比较相同输出在真实轨迹里的差异。"
    : "加载示例并提交，观察运行结果与排查提示。";
  byId("demoButtons").replaceChildren(...examples.map(example => button(
    "加载" + example.title,
    () => loadCode(example.source_code, "已载入「" + example.title + "」，可以提交评测。"),
  )));
}

function selectProblem() {
  currentProblem = problems.find(item => item.id === problemSelect.value);
  if (!currentProblem) return;
  byId("labTitle").textContent = currentProblem.title;
  byId("labCategory").textContent = currentProblem.category;
  byId("labDescription").textContent = currentProblem.description;
  byId("labAssessment").textContent = currentProblem.assessment_scope || "";
  textList("labObjectives", currentProblem.objectives || []);
  textList("labRequirements", currentProblem.requirements || []);
  textList("labCheckpoints", currentProblem.checkpoints || []);
  byId("predictionText").value = localDraft("prediction", "");
  codeField.value = localDraft("code", currentProblem.starter_code);
  codeField.scrollTop = codeField.scrollLeft = 0;
  loadExamples(currentProblem);
  resetResult();
  restoreRecentAttempt();
  refreshEditor();
}

function loadCode(source, announce) {
  codeField.value = source;
  codeField.scrollTop = codeField.scrollLeft = 0;
  saveDraft("code", source);
  refreshEditor();
  if (announce) {
    byId("submissionNotice").textContent = announce;
    byId("submissionNotice").hidden = false;
  }
}

function indentSelection(outdent) {
  const source = codeField.value;
  const { selectionStart: start, selectionEnd: end } = codeField;
  const firstLine = start ? source.lastIndexOf("\n", start - 1) + 1 : 0;
  if (!outdent && start === end) {
    applyEditorEdit(codeField, "    ", start, end, start + 4);
    return;
  }
  const nextLine = source.indexOf("\n", start !== end && source[end - 1] === "\n" ? end - 1 : end);
  const lastLine = nextLine < 0 ? source.length : nextLine;
  const selected = source.slice(firstLine, lastLine);
  const adjusted = selected.split("\n").map(line => outdent ? line.replace(/^(?: {1,4}|\t)/, "") : "    " + line);
  const replacement = adjusted.join("\n");
  if (start === end) {
    applyEditorEdit(codeField, replacement, firstLine, lastLine, Math.max(firstLine, start + replacement.length - selected.length));
    return;
  }
  const tail = end > lastLine ? 1 : 0;
  applyEditorEdit(codeField, replacement, firstLine, lastLine, firstLine, firstLine + replacement.length + tail);
}

codeField.addEventListener("input", () => {
  refreshEditor();
  saveDraft("code", codeField.value);
});
codeField.addEventListener("scroll", syncEditorScroll);
codeField.addEventListener("keydown", event => {
  if (event.isComposing) return;
  if (event.key === "Escape") {
    tabMovesFocus = true;
    return;
  }
  if (event.key === "Tab" && tabMovesFocus) {
    tabMovesFocus = false;
    return;
  }
  tabMovesFocus = false;
  if (event.key === "Tab" && !event.ctrlKey && !event.altKey && !event.metaKey) {
    event.preventDefault();
    indentSelection(event.shiftKey);
  } else if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) {
    event.preventDefault();
    byId("runBtn").click();
  } else if (event.key === "Enter" && !event.altKey) {
    event.preventDefault();
    const { selectionStart: start, selectionEnd: end, value } = codeField;
    const before = value.slice(start ? value.lastIndexOf("\n", start - 1) + 1 : 0, start);
    const indent = before.match(/^[ \t]*/)[0] + (before.trimEnd().endsWith("{") ? "    " : "");
    applyEditorEdit(codeField, "\n" + indent, start, end, start + indent.length + 1);
  }
});
byId("predictionText").addEventListener("input", event => saveDraft("prediction", event.target.value));
problemSelect.addEventListener("change", selectProblem);
byId("resetCode").addEventListener("click", () => loadCode(currentProblem.starter_code, "已恢复本题的初始代码。"));
byId("studentId").addEventListener("change", () => {
  if (!currentProblem) return;
  resetResult();
  restoreRecentAttempt();
});
byId("studentAttempt").addEventListener("change", event => {
  const entries = listAttempts(currentProblem.id, studentId());
  const index = entries.findIndex(item => String(item.data.submission_id) === event.target.value);
  if (index >= 0) showAttempt(entries[index], entries[index + 1]);
});

byId("runBtn").addEventListener("click", async () => {
  if (running || !currentProblem) return;
  const notice = byId("submissionNotice");
  notice.hidden = false;
  if (!codeField.value.trim()) {
    notice.textContent = "请输入实验代码。";
    codeField.focus();
    return;
  }
  running = true;
  const controls = [byId("runBtn"), problemSelect, byId("resetCode"), byId("studentId"), byId("studentAttempt"),
    ...byId("demoButtons").querySelectorAll("button")];
  controls.forEach(control => control.disabled = true);
  notice.textContent = "正在连接评测服务…";
  byId("studentResult").setAttribute("aria-busy", "true");
  const owner = studentId();
  const prediction = byId("predictionText").value;
  const problemId = currentProblem.id;
  const submittedSource = codeField.value;
  const digest = sourceDigest(submittedSource);
  const previous = listAttempts(problemId, owner)[0];
  let latest;
  let feedbackPending = false;
  try {
    for await (const event of submissionEvents({
      problem_id: problemId,
      source_code: submittedSource,
      student_id: owner,
    })) {
      if (event.type === "progress") {
        const total = event.case_total ? "（用例 " + (event.case_index || 1) + "/" + event.case_total + "）" : "";
        notice.textContent = ({
          queued: "等待空闲的评测容器…", compiling: "正在编译程序…", running: "正在运行并采集轨迹…",
        }[event.stage] || "正在评测…") + total;
      } else if (event.type === "result") {
        feedbackPending = Boolean(event.feedback_pending);
        latest = { data: event.data, prediction, createdAt: new Date().toISOString(), submittedSource, digest: await digest };
        saveAttempt(latest, owner);
        refreshHistory(latest.data.submission_id);
        showAttempt(latest, previous, feedbackPending);
        byId("studentResult").removeAttribute("aria-busy");
        notice.hidden = !feedbackPending;
        if (feedbackPending) notice.textContent = "判分已完成，AI 正在补充提示。";
      } else if (event.type === "feedback" && latest) {
        feedbackPending = false;
        latest.data.ai_feedback = event.ai_feedback;
        saveAttempt(latest, owner);
        if (displayedAttempt === latest.data.submission_id) resultController.setFeedback(event.ai_feedback);
      } else if (event.type === "error") {
        throw new Error(typeof event.detail === "string" ? event.detail : "评测服务请求失败。");
      }
    }
    if (!latest || feedbackPending) throw new Error("评测连接提前中断。");
    notice.hidden = true;
  } catch (error) {
    if (latest) {
      resultController?.setFeedback(latest.data.ai_feedback);
      notice.hidden = false;
      notice.textContent = "判分已保存，AI 提示未送达。本次可继续查看本地规则提示。";
    } else {
      notice.hidden = false;
      notice.textContent = error.message || "评测连接中断，请重试。";
    }
  } finally {
    byId("studentResult").removeAttribute("aria-busy");
    controls.forEach(control => control.disabled = false);
    running = false;
  }
});

function showView(teacher) {
  byId("studentView").hidden = teacher;
  byId("teacherView").hidden = !teacher;
  byId(teacher ? "studentNav" : "teacherNav").removeAttribute("aria-current");
  byId(teacher ? "teacherNav" : "studentNav").setAttribute("aria-current", "page");
}
byId("studentNav").addEventListener("click", () => showView(false));
byId("teacherNav").addEventListener("click", () => showView(true));

async function start() {
  const response = await fetch("/api/problems");
  if (!response.ok) throw new Error("加载实验失败");
  problems = await response.json();
  for (const item of problems) {
    const option = el("option", item.title);
    option.value = item.id;
    problemSelect.append(option);
  }
  selectProblem();
  problemSelect.disabled = byId("runBtn").disabled = !problems.length;
  initTeacher({ problems, renderResult });
}
start().catch(() => {
  byId("labTitle").textContent = "实验列表加载失败";
  byId("labDescription").textContent = "请确认评测服务已启动，然后刷新页面。";
});
