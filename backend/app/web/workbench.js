import { initTeacher } from "./teacher.js";
import { processDemos } from "./demos.js";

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
  const events = trace.timeline || [];
  if (!events.length) {
    const legacy = trace.key_events_preview || [];
    view.append(legacy.length ? el("pre", legacy.join("\n")) : el("p", "没有可用的关键事件。", "muted"));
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
    view.replaceChildren(scroll, readout);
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
  const highlights = events.filter(event => focusKinds.has(event.kind));
  createLanes(focusEvent || !highlights.length ? events : highlights);
  if (highlights.length && highlights.length !== events.length) {
    let showAll = Boolean(focusEvent);
    const toggle = button(showAll ? "只看关键事件" : "查看全部已采集事件", () => {
      showAll = !showAll;
      createLanes(showAll ? events : highlights);
      toggle.textContent = showAll ? "只看关键事件" : "查看全部已采集事件";
      view.prepend(toggle);
    }, "text-button");
    view.prepend(toggle);
  }
  if (trace.timeline_truncated || trace.truncated) {
    view.append(el("p", "轨迹达到长度上限，当前展示已保留的事件。", "muted"));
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

function renderResult(data, container) {
  const overall = data.trace_summary || {};
  const cases = overall.case_results?.length ? overall.case_results : [{
    ...data, id: "basic", title: "基础用例", trace_summary: overall
  }];
  const header = el("div", undefined, "result-header");
  const grade = el("h3", statusLabels[data.status] || data.status,
    data.passed ? "status-passed" : "status-failed");
  header.append(grade, el("small", "提交 #" + data.submission_id + " · " +
    cases.filter(item => item.status === "PASSED").length + "/" + (overall.case_total || cases.length) + " 用例通过"));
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
  let active = 0;
  let evidenceId;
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
    if (active === 2) {
      const primaryCase = cases.find(current => current.id === overall.primary_case) || cases[0];
      const primaryTrace = primaryCase.trace_summary || {};
      const firstFailed = (primaryTrace.grading_checks || []).find(check => check.outcome === "failed");
      const hints = data.ai_feedback || {};
      const accordion = el("div", undefined, "hints");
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
        const source = hints.source || "";
        let sourceLabel = "";
        if (source === "rule_fallback") sourceLabel = "本地规则";
        else if (source.startsWith("llm:")) sourceLabel = "AI 模型 " + source.slice(4);
        const caseLabel = "提示基于「" + primaryCase.title + "」";
        content.append(el("p", sourceLabel ? caseLabel + " · " + sourceLabel : caseLabel, "muted"), accordion);
      } else content.append(el("p", "这次提交没有保存提示。", "muted"));
      return;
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

  select.addEventListener("change", () => changeTab(active));
  container.replaceChildren(header, picker, tabBar, content);
  paint();
}

const codeField = byId("code");
const problemSelect = byId("problemSelect");
let currentProblem;
let problems = [];
let running = false;
let highlightedCode;
const tokenPattern = /(\/\*[\s\S]*?(?:\*\/|$)|\/\/[^\n]*)|("(?:\\.|[^"\\\n])*"?|'(?:\\.|[^'\\\n])*'?)|(^[ \t]*#[^\n]*)|\b(\d+(?:\.\d+)?)\b|\b(auto|break|case|char|const|continue|default|do|double|else|enum|extern|float|for|goto|if|int|long|register|return|short|signed|sizeof|static|struct|switch|typedef|union|unsigned|void|volatile|while|NULL)\b/gm;
const tokenClasses = ["comment", "string", "directive", "number", "keyword"];

function syncEditorScroll() {
  byId("highlight").scrollTop = codeField.scrollTop;
  byId("highlight").scrollLeft = codeField.scrollLeft;
  byId("lineNumbers").parentElement.scrollTop = codeField.scrollTop;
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
  byId("demoPicker").hidden = currentProblem.id !== "proc_fork_wait";
  byId("demoPicker").open = false;
  resetResult();
  refreshEditor();
}

function loadCode(source, announce) {
  codeField.value = source;
  codeField.scrollTop = codeField.scrollLeft = 0;
  saveDraft("code", source);
  resetResult();
  refreshEditor();
  if (announce) {
    byId("submissionNotice").textContent = announce;
    byId("submissionNotice").hidden = false;
  }
}

codeField.addEventListener("input", () => {
  refreshEditor();
  saveDraft("code", codeField.value);
});
codeField.addEventListener("scroll", syncEditorScroll);
byId("predictionText").addEventListener("input", event => saveDraft("prediction", event.target.value));
problemSelect.addEventListener("change", selectProblem);
byId("resetCode").addEventListener("click", () => loadCode(currentProblem.starter_code, "已恢复本题的初始代码。"));
byId("demoOk").addEventListener("click", () => loadCode(processDemos.reaped, "已载入正确回收样例，可以提交评测。"));
byId("demoFail").addEventListener("click", () => loadCode(processDemos.unreaped, "已载入漏回收样例，先预测它会在哪项检查失败。"));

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
  const controls = [byId("runBtn"), problemSelect, byId("resetCode"), byId("demoOk"), byId("demoFail")];
  controls.forEach(control => control.disabled = true);
  notice.textContent = "正在编译、运行用例并采集轨迹…";
  byId("studentResult").setAttribute("aria-busy", "true");
  try {
    const response = await fetch("/api/submissions", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        problem_id: currentProblem.id,
        source_code: codeField.value,
        student_id: byId("studentId").value.trim() || "anonymous"
      })
    });
    if (!response.ok) throw new Error(response.status === 422 ? "请输入有效的实验代码。" : "评测服务请求失败，请重试。");
    renderResult(await response.json(), byId("studentResult"));
    notice.hidden = true;
  } catch (error) {
    notice.textContent = error.message || "评测服务请求失败，请重试。";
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
