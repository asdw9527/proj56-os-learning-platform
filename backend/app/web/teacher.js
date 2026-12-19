import { diagnosticLabel, feedbackSource } from './diagnostics.js';

const statusLabels = {
  PASSED: '通过',
  FAILED: '未通过',
  COMPILE_ERROR: '编译失败',
  TIMEOUT: '运行超时',
  RUNTIME_ERROR: '运行失败',
  SANDBOX_ERROR: '沙箱异常',
  TRACE_ERROR: '轨迹不可用',
};

const issueLabels = {
  POSSIBLE_UNREAPED_CHILD_PROCESS: '子进程未见回收',
  POSSIBLE_MUTEX_DEADLOCK: '疑似互斥锁阻塞',
  FUTEX_WAIT_TIMEOUT: '线程等待超时（futex）',
  POSSIBLE_PIPE_OR_IO_BLOCKING: '疑似管道或 I/O 阻塞',
  POSSIBLE_WAIT_DEADLOCK: '疑似等待阻塞',
  PROCESS_WAIT_TIMEOUT: '等待子进程超时',
  EXECUTION_TIMEOUT: '执行超时',
  MEMORY_SEGFAULT: '内存访问异常',
  MEMORY_ABORT_OR_ASSERT_FAIL: '程序中止或断言失败',
  BROKEN_PIPE_SIGNAL: '管道断开信号',
  BROKEN_PIPE_WRITE: '写入已关闭的管道',
  FILE_ACCESS_OR_PATH_ERROR: '文件路径或权限错误',
  RESOURCE_LIMIT_EXCEEDED: '资源申请失败',
  NON_ZERO_EXIT: '非零退出',
  OUTPUT_MISMATCH: '输出不符',
  PIPE_BEHAVIOR_MISMATCH: '管道行为不符',
  FILE_BEHAVIOR_MISMATCH: '文件行为不符',
  CHILD_CREATED_FAILED: '创建子进程未通过',
  CHILDREN_REAPED_FAILED: '子进程回收未通过',
  PROCESS_OUTPUT_ORDER_FAILED: '父子进程输出顺序未通过',
  STDOUT_FAILED: '标准输出未通过',
  WORKER_THREADS_STARTED_FAILED: '工作线程创建未通过',
  PIPE_CREATED_FAILED: '管道创建未通过',
  PIPE_REACHED_EOF_FAILED: '管道未读到 EOF',
  PIPE_ENDS_CLOSED_FAILED: '管道端点未关闭',
  FILE_OPENED_FAILED: '文件打开未通过',
  FILE_ROUND_TRIP_FAILED: '文件读写未通过',
  FILE_CLOSED_FAILED: '文件关闭未通过',
};

const issueName = id => issueLabels[id] || diagnosticLabel(id);

const pageSize = 12;
const dateFormat = new Intl.DateTimeFormat('zh-CN', {
  dateStyle: 'short',
  timeStyle: 'short',
});
const percentages = new Intl.NumberFormat('zh-CN', {
  style: 'percent',
  maximumFractionDigits: 1,
});

function node(tag, text, className) {
  const element = document.createElement(tag);
  if (text) element.textContent = text;
  if (className) element.className = className;
  return element;
}

function localDate(value) {
  const date = new Date(value);
  return value && Number.isFinite(date.valueOf()) ? dateFormat.format(date) : '—';
}

function setOptions(select, label, choices) {
  const selected = select.value;
  select.replaceChildren(new Option(label, ''));
  for (const [value, text] of choices) {
    select.add(new Option(text, value));
  }
  if (choices.some(([value]) => value === selected)) select.value = selected;
}

function renderStats(container, stats, selectIssue) {
  const cards = stats.labs.map(lab => {
    const heading = node('h4', lab.title);
    const summary = node('p', '', 'teacher-stat-value');
    const rate = lab.total ? percentages.format(lab.passed / lab.total) : '—';
    const progress = node('progress');
    progress.max = lab.total || 1;
    progress.value = lab.passed;
    progress.setAttribute('aria-label', lab.title + '通过率');
    summary.append(node('strong', rate), node('span', lab.passed + ' / ' + lab.total + ' 次提交'));
    const card = node('section', '', 'teacher-stat-card');
    card.append(heading, summary, progress);
    return card;
  });
  if (stats.issues.length) {
    const issues = node('section', '', 'teacher-issues');
    issues.append(node('h4', '常见诊断'));
    for (const issue of stats.issues.slice(0, 6)) {
      const button = node(
        'button',
        issueName(issue.id) + ' · ' + issue.count,
        'teacher-issue-filter',
      );
      button.type = 'button';
      button.onclick = () => selectIssue(issue.id);
      issues.append(button);
    }
    cards.push(issues);
  }
  container.replaceChildren(...cards);
}

function renderRecords(container, items, showDetail) {
  if (!items.length) {
    container.replaceChildren(node('p', '没有符合条件的提交。', 'teacher-empty'));
    return;
  }
  const table = node('table', '', 'teacher-table');
  const headers = ['编号', '实验', '学生', '结果', '时间', '诊断'];
  const heading = table.createTHead().insertRow();
  for (const label of headers) {
    const cell = node('th', label);
    cell.scope = 'col';
    heading.append(cell);
  }
  const body = table.createTBody();
  for (const item of items) {
    const row = body.insertRow();
    const record = node('button', '#' + item.submission_id, 'teacher-record-button');
    record.type = 'button';
    record.setAttribute('aria-label', '查看提交 #' + item.submission_id);
    record.onclick = () => showDetail(item.submission_id);
    row.insertCell().append(record);
    row.insertCell().textContent = item.problem_title;
    row.insertCell().textContent = item.student_id || '匿名';
    const status = row.insertCell();
    status.dataset.status = item.status;
    status.textContent = statusLabels[item.status] || item.status;
    row.insertCell().textContent = localDate(item.created_at);
    row.insertCell().textContent = item.diagnostic_tags.map(issueName).join('、') || '—';
  }
  container.replaceChildren(table);
}

export function initTeacher({ problems, renderResult }) {
  const byId = id => document.getElementById(id);
  const login = byId('teacherLogin');
  const tokenInput = byId('teacherToken');
  const notice = byId('teacherNotice');
  const content = byId('teacherContent');
  const statsContainer = byId('teacherStats');
  const refreshButton = byId('teacherRefresh');
  const filters = byId('teacherFilters');
  const problemSelect = byId('teacherProblem');
  const studentInput = byId('teacherStudent');
  const statusSelect = byId('teacherStatus');
  const issueSelect = byId('teacherIssue');
  const records = byId('teacherSubmissions');
  const prev = byId('teacherPrev');
  const next = byId('teacherNext');
  const page = byId('teacherPage');
  const detail = byId('teacherDetail');
  let token = '';
  let offset = 0;
  let recordsRequest = 0;
  let detailRequest = 0;
  let session = 0;

  setOptions(problemSelect, '全部实验', problems.map(problem => [problem.id, problem.title]));
  setOptions(statusSelect, '全部结果', Object.entries(statusLabels));
  setOptions(issueSelect, '全部诊断', []);

  async function fetchTeacher(path) {
    const response = await fetch('/api/teacher' + path, {
      headers: { 'X-Teacher-Token': token },
      cache: 'no-store',
    });
    if (response.status === 503) throw new Error('教师入口尚未启用。');
    if (response.status === 403) throw new Error('教师口令无效，请重新登录。');
    if (!response.ok) throw new Error('读取教师数据失败，请重试。');
    return response.json();
  }

  function lock() {
    session++;
    token = '';
    tokenInput.value = '';
    recordsRequest++;
    detailRequest++;
    content.hidden = true;
    login.hidden = false;
    records.replaceChildren();
    detail.replaceChildren();
    statsContainer.replaceChildren();
    filters.reset();
    setOptions(issueSelect, '全部诊断', []);
    page.textContent = '';
    refreshButton.disabled = false;
    notice.textContent = '';
  }

  function showStats(stats) {
    const labs = stats.labs.map(lab => [lab.problem_id, lab.title]);
    const issues = stats.issues.map(issue => [issue.id, issueName(issue.id)]);
    setOptions(problemSelect, '全部实验', labs);
    setOptions(issueSelect, '全部诊断', issues);
    renderStats(statsContainer, stats, id => {
      filters.reset();
      issueSelect.value = id;
      offset = 0;
      loadRecords();
    });
  }

  async function showDetail(id) {
    const request = ++detailRequest;
    detail.replaceChildren(node('p', '正在读取提交…', 'teacher-empty'));
    try {
      const data = await fetchTeacher('/submissions/' + id);
      if (request !== detailRequest) return;
      const meta = node('p', [
        '提交 #' + id,
        data.problem_title,
        data.student_id || '匿名',
        localDate(data.created_at),
      ].join(' · '), 'teacher-detail-meta');
      const result = node('div', '', 'teacher-detail-result result');
      detail.replaceChildren(meta, result);
      const source = feedbackSource(data.ai_feedback || {});
      if (source) result.before(node('p', '提示来源 · ' + source, 'muted teacher-feedback-source'));
      if (typeof data.source_code === 'string') {
        const sourceView = node('details', '', 'teacher-source');
        sourceView.append(node('summary', '查看提交源码 · main.c'));
        const pre = node('pre');
        pre.append(node('code', data.source_code));
        sourceView.append(pre);
        result.before(sourceView);
      }
      renderResult(data, result);
    } catch (error) {
      if (request === detailRequest) detail.replaceChildren(node('p', error.message, 'teacher-empty'));
    }
  }

  async function loadRecords() {
    const request = ++recordsRequest;
    detailRequest++;
    detail.replaceChildren();
    const params = new URLSearchParams({ limit: pageSize, offset });
    if (problemSelect.value) params.set('problem_id', problemSelect.value);
    if (studentInput?.value.trim()) params.set('student_id', studentInput.value.trim());
    if (statusSelect.value) params.set('status', statusSelect.value);
    if (issueSelect.value) params.set('issue', issueSelect.value);
    prev.disabled = next.disabled = true;
    records.replaceChildren(node('p', '正在读取提交…', 'teacher-empty'));
    try {
      const result = await fetchTeacher('/submissions?' + params);
      if (request !== recordsRequest) return;
      renderRecords(records, result.items, showDetail);
      page.textContent = result.total
        ? '第 ' + (Math.floor(result.offset / result.limit) + 1) + ' 页，共 ' + result.total + ' 条'
        : '0 条提交';
      prev.disabled = result.offset === 0;
      next.disabled = result.total <= result.offset + result.limit;
      return true;
    } catch (error) {
      if (request !== recordsRequest) return;
      records.replaceChildren(node('p', error.message, 'teacher-empty'));
      page.textContent = '';
      return false;
    }
  }

  login.addEventListener('submit', async event => {
    event.preventDefault();
    if (!tokenInput.value) {
      notice.textContent = '请输入教师口令。';
      return;
    }
    session++;
    token = tokenInput.value;
    tokenInput.disabled = true;
    const submitButton = login.querySelector('[type=submit]');
    if (submitButton) submitButton.disabled = true;
    notice.textContent = '正在验证教师口令…';
    try {
      const stats = await fetchTeacher('/stats');
      showStats(stats);
      login.hidden = true;
      content.hidden = false;
      offset = 0;
      notice.textContent = '';
      loadRecords();
    } catch (error) {
      lock();
      notice.textContent = error.message;
    } finally {
      tokenInput.value = '';
      tokenInput.disabled = false;
      if (submitButton) submitButton.disabled = false;
    }
  });
  refreshButton.addEventListener('click', async () => {
    const currentSession = session;
    refreshButton.disabled = true;
    notice.textContent = '正在刷新数据…';
    try {
      const [stats, recordsLoaded] = await Promise.all([fetchTeacher('/stats'), loadRecords()]);
      if (session !== currentSession) return;
      const oldProblem = problemSelect.value;
      const oldIssue = issueSelect.value;
      showStats(stats);
      let updated = recordsLoaded;
      if (oldProblem !== problemSelect.value || oldIssue !== issueSelect.value) {
        offset = 0;
        updated = await loadRecords();
      }
      if (session === currentSession) {
        notice.textContent = updated === false ? '统计已刷新，提交记录读取失败，请重试。' : '教学数据已刷新。';
      }
    } catch (error) {
      if (session === currentSession) notice.textContent = error.message;
    } finally {
      if (session === currentSession) refreshButton.disabled = false;
    }
  });
  filters.addEventListener('submit', event => {
    event.preventDefault();
    offset = 0;
    loadRecords();
  });
  for (const select of [problemSelect, statusSelect, issueSelect]) {
    select.addEventListener('change', () => {
      offset = 0;
      loadRecords();
    });
  }
  prev.addEventListener('click', () => {
    offset = Math.max(0, offset - pageSize);
    loadRecords();
  });
  next.addEventListener('click', () => {
    offset += pageSize;
    loadRecords();
  });
  byId('teacherLogout')?.addEventListener('click', lock);
}
