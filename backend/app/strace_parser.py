from __future__ import annotations

import re
from collections import Counter, deque
from dataclasses import dataclass, field

# -f -o 写到文件时使用数字 PID，写到终端时可能使用 [pid N]。
LINE_RE = re.compile(
    r"^(?:(?:\[pid\s+(?P<bracket_pid>\d+)\]|(?P<file_pid>\d+))\s+)?"
    r"(?P<timestamp>\d{2}:\d{2}:\d{2}\.\d+)\s+(?P<body>.*)$"
)
SYSCALL_RE = re.compile(
    r"^(?P<name>[a-zA-Z0-9_]+)\((?P<args>.*)\)\s+=\s+"
    r"(?P<ret>.*?)(?:\s+<[0-9.]+>)?\s*$"
)
UNFINISHED_RE = re.compile(
    r"(?P<name>[a-zA-Z0-9_]+)\((?P<args>.*?)\s*<unfinished \.\.\.>\s*$"
)
RESUMED_RE = re.compile(r"^<\.\.\. (?P<name>[a-zA-Z0-9_]+) resumed>(?P<tail>.*)$")
SIGNAL_RE = re.compile(r"^---\s+(?P<sig>SIG[A-Z0-9]+)\s+\{(?P<detail>.*?)\}\s+---\s*$")
KILLED_RE = re.compile(r"^\+\+\+\s+killed by\s+(?P<sig>SIG[A-Z0-9]+)")
EXITED_RE = re.compile(r"^\+\+\+\s+exited with\s+(?P<code>\d+)\s+\+\+\+$")
ERRNO_RE = re.compile(r"^-1\s+(?P<errno>E[A-Z0-9]+)\s*\((?P<errmsg>[^)]+)\)")
NON_CHILD_CLONE_FLAGS = re.compile(r"\b(?:CLONE_THREAD|CLONE_PARENT)\b")
TERMINAL_WAIT_STATUS = re.compile(r"\bWIF(?:EXITED|SIGNALED)\(")
NULL_WAIT_STATUS = re.compile(r"^[^,]+,\s*NULL,\s*(?P<options>[^,]+)")
NON_TERMINAL_WAIT_OPTIONS = re.compile(r"\b(?:WUNTRACED|WSTOPPED|WCONTINUED)\b")
PEEK_WAIT_OPTION = re.compile(r"\bWNOWAIT\b")
WAITID_EXIT_CODE = re.compile(r"\bsi_code=CLD_(?:EXITED|KILLED|DUMPED)\b")
WAITID_PID = re.compile(r"\bsi_pid=(\d+)\b")
FUTEX_WAIT_RE = re.compile(r"^[^,]+,\s*FUTEX_(?:WAIT\w*|LOCK_PI\w*)\b")

SPAWN_SYSCALLS = {"fork", "vfork", "clone", "clone3"}
WAIT_SYSCALLS = {"wait4", "waitpid", "waitid"}
MAX_PROCESS_CHILDREN = 128
MAX_TIMELINE_EVENTS = 120
TRACE_GAP = "--- PROJ56 TRACE GAP ---"

IO_ACTIONS = {
    "open": "打开文件",
    "openat": "打开文件",
    "openat2": "打开文件",
    "creat": "创建文件",
    "close": "关闭描述符",
    "read": "读取数据",
    "readv": "读取数据",
    "write": "写入数据",
    "writev": "写入数据",
    "pipe": "创建管道",
    "pipe2": "创建管道",
    "lseek": "调整文件偏移",
    "_llseek": "调整文件偏移",
    "dup": "复制描述符",
    "dup2": "复制描述符",
    "dup3": "复制描述符",
    "mmap": "建立内存映射",
    "mmap2": "建立内存映射",
    "munmap": "解除内存映射",
    "msync": "同步文件映射",
}

# 动态链接器启动阶段的常见噪声路径
LOADER_NOISE_HINTS = (
    "/etc/ld.so",
    "/lib/",
    "/usr/lib/",
    "ld-linux",
    "libc.so",
    "libpthread.so",
)

KEY_SYSCALLS = {
    *SPAWN_SYSCALLS, *WAIT_SYSCALLS, *IO_ACTIONS, "execve",
    "futex",
    "mmap", "munmap", "brk", "mprotect", "shmget", "shmat", "kill", "tgkill",
}


@dataclass
class TraceSummary:
    total_lines: int = 0
    filtered_syscalls: int = 0
    syscall_counts: dict[str, int] = field(default_factory=dict)
    failed_syscalls: list[dict[str, str]] = field(default_factory=list)
    signals: list[dict[str, str]] = field(default_factory=list)
    unfinished_tail: list[dict[str, str]] = field(default_factory=list)
    diagnostic_tags: list[str] = field(default_factory=list)
    key_events_preview: list[str] = field(default_factory=list)
    main_pid: str | None = None
    events: list[dict[str, str]] = field(default_factory=list, repr=False)
    timeline: list[dict[str, str]] = field(default_factory=list)
    timeline_truncated: bool = False
    process_lifecycle: dict[str, bool | list[str]] = field(default_factory=lambda: {
        "tracked": False,
        "child_pids": [],
        "reaped_child_pids": [],
    })

    def to_dict(self) -> dict:
        return {
            "total_lines": self.total_lines,
            "filtered_syscalls": self.filtered_syscalls,
            "syscall_counts": self.syscall_counts,
            "failed_syscalls": self.failed_syscalls,
            "signals": self.signals,
            "unfinished_tail": self.unfinished_tail,
            "diagnostic_tags": self.diagnostic_tags,
            "key_events_preview": self.key_events_preview,
            "process_lifecycle": self.process_lifecycle,
            "main_pid": self.main_pid,
            "timeline": self.timeline,
            "timeline_truncated": self.timeline_truncated,
        }


@dataclass
class _TraceLine:
    number: int
    timestamp: str
    pid: str

    def event(
        self,
        syscall: str,
        kind: str,
        detail: str,
        args: str = "",
        result: str = "",
        child_pid: str | None = None,
        started_id: str | None = None,
    ) -> dict[str, str]:
        entry = {
            "id": f"trace-{self.number}",
            "timestamp": self.timestamp,
            "pid": self.pid,
            "syscall": syscall,
            "kind": kind,
            "detail": detail,
            "args": args,
            "result": result,
        }
        if child_pid is not None:
            entry["child_pid"] = child_pid
        if started_id is not None:
            entry["started_id"] = started_id
        return entry


@dataclass
class _PendingCall:
    line: _TraceLine
    name: str
    args: str


def timeline_entry(event: dict[str, str]) -> dict[str, str]:
    # 评分使用完整字段，界面只展示摘要长度的参数和返回值。
    entry = dict(event)
    for key, limit in (("args", 256), ("result", 160)):
        if len(entry[key]) > limit:
            entry[key] = entry[key][:limit] + "…"
    return entry


def is_futex_wait(syscall: str, args: str) -> bool:
    return syscall in {"futex", "futex_time64"} and FUTEX_WAIT_RE.match(args) is not None


def _is_loader_noise(name: str, args: str) -> bool:
    if name == "openat" and args.startswith('AT_FDCWD, "linux-vdso.so.1", O_RDONLY'):
        # ASan's symbolizer probes the virtual DSO as if it were an on-disk library.
        return True
    if name in {"openat", "access", "newfstatat", "stat", "readlink"}:
        return any(hint in args for hint in LOADER_NOISE_HINTS)
    return False


def _reaped_pid(name: str, args: str, result: str) -> str | None:
    if PEEK_WAIT_OPTION.search(args):
        return None
    if name == "waitid":
        pid = WAITID_PID.search(args)
        if result == "0" and pid and WAITID_EXIT_CODE.search(args):
            return pid.group(1)
        return None
    if not result.isdecimal() or result == "0":
        return None
    null_status = NULL_WAIT_STATUS.match(args)
    # 不获取状态时，只有未请求接收停止或继续事件才能推断回收。
    if TERMINAL_WAIT_STATUS.search(args) or (
        null_status and not NON_TERMINAL_WAIT_OPTIONS.search(null_status.group("options"))
    ):
        return result
    return None


def parse_strace_log(raw_log: str, timed_out: bool = False, exit_code: int = 0) -> TraceSummary:
    summary = TraceSummary()
    if not raw_log:
        if timed_out:
            summary.diagnostic_tags.append("EXECUTION_TIMEOUT")
        return summary

    lines = raw_log.splitlines()
    summary.total_lines = len(lines)

    counts: Counter[str] = Counter()
    # 一个线程至多有一个尚未完成的调用。保留完整参数以重组 resumed 行。
    unfinished: dict[str, _PendingCall] = {}
    interrupted: dict[str, _PendingCall] = {}
    seen_signals: set[str] = set()
    seen_signal_events: set[tuple[str, str]] = set()
    failed_errnos: set[str] = set()
    preview: deque[str] = deque(maxlen=25)
    main_pid: str | None = None
    children: dict[str, bool] = {}
    lifecycle_truncated = False

    for number, line in enumerate(lines, start=1):
        line = line.strip()
        if line == TRACE_GAP:
            # 缺口之前启动的调用无法与缺口之后的恢复记录可靠配对。
            unfinished.clear()
            interrupted.clear()
            lifecycle_truncated = True
            summary.timeline_truncated = True
            continue
        prefix = LINE_RE.match(line)
        pid = (prefix.group("file_pid") or prefix.group("bracket_pid") or "main") if prefix else "main"
        body = prefix.group("body") if prefix else line
        trace_line = _TraceLine(number, prefix.group("timestamp") if prefix else "", pid)
        started_id = None

        exited = EXITED_RE.match(body)
        if exited:
            code = exited.group("code")
            summary.events.append(trace_line.event(
                "exit", "exit", f"进程以状态码 {code} 退出", result=code
            ))
            continue

        # 1. 信号捕获
        signal = SIGNAL_RE.match(body)
        killed = KILLED_RE.match(body)
        if signal or killed:
            if signal:
                sig, detail = signal.group("sig", "detail")
            else:
                sig, detail = killed.group("sig"), "killed by signal"
            event = (pid, sig)
            if sig != "SIGCHLD":
                seen_signals.add(sig)
                if event not in seen_signal_events:
                    seen_signal_events.add(event)
                    if len(summary.signals) < 20:
                        summary.signals.append({"pid": pid, "signal": sig, "detail": detail[:160]})
                    preview.append(f"[SIGNAL] pid={pid} {sig} ({detail[:80]})")
            if killed:
                summary.events.append(trace_line.event(
                    "exit", "exit", f"进程因 {sig} 退出", result=sig
                ))
            elif sig != "SIGCHLD":
                summary.events.append(trace_line.event(
                    sig, "signal", f"进程收到 {sig}", args=detail
                ))
            continue

        if not prefix:
            continue

        # 2. 未返回系统调用（为同步和 I/O 等待提供线索）
        pending = UNFINISHED_RE.match(body)
        if pending:
            if main_pid is None:
                main_pid = pid
            interrupted.pop(pid, None)
            name, args = pending.group("name", "args")
            unfinished[pid] = _PendingCall(trace_line, name, args)
            continue
        resumed = RESUMED_RE.match(body)
        if resumed:
            original = unfinished.get(pid)
            if not original or original.name != resumed.group("name"):
                continue
            del unfinished[pid]
            started_id = f"trace-{original.line.number}"
            body = f"{original.name}({original.args}{resumed.group('tail')}"

        # 3. 常规系统调用
        sc_m = SYSCALL_RE.match(body)
        if not sc_m:
            continue

        if main_pid is None:
            main_pid = pid
        name, args, ret = sc_m.group("name", "args", "ret")
        interrupted.pop(pid, None)
        # 超时信号可能让阻塞中的调用以 ERESTART 返回给内核。
        if timed_out and ret.startswith("? ERESTART"):
            interrupted[pid] = _PendingCall(trace_line, name, args)

        if _is_loader_noise(name, args):
            continue

        summary.filtered_syscalls += 1
        if name in KEY_SYSCALLS:
            counts[name] += 1

        err_m = ERRNO_RE.match(ret)
        if err_m:
            errno_code, errmsg = err_m.group("errno", "errmsg")
            # futex 值在进入内核前改变时，等待会正常返回 EAGAIN。
            if not (errno_code == "EAGAIN" and name in {"futex", "futex_time64", "futex_waitv"}):
                failed_errnos.add(errno_code)
            if len(summary.failed_syscalls) < 20:
                summary.failed_syscalls.append({
                    "pid": pid,
                    "syscall": name,
                    "args": args[:120],
                    "errno": errno_code,
                    "message": errmsg,
                })
            preview.append(f"[ERR] pid={pid} {name}({args[:60]}) -> {errno_code}")
            summary.events.append(trace_line.event(
                name, "error", f"{name} 调用失败（{errno_code}）", args, ret
            ))

        if name in SPAWN_SYSCALLS and ret.isdecimal() and ret != "0":
            if not NON_CHILD_CLONE_FLAGS.search(args):
                summary.events.append(trace_line.event(
                    name, "spawn", f"创建子进程 {ret}", args, ret, child_pid=ret, started_id=started_id
                ))
                if pid == main_pid and pid != "main":
                    if len(children) < MAX_PROCESS_CHILDREN or ret in children:
                        children[ret] = False
                    else:
                        lifecycle_truncated = True
                    preview.append(f"[PROCESS] pid={pid} {name}() 创建子进程 pid={ret}")
            elif "CLONE_THREAD" in args:
                summary.events.append(trace_line.event(
                    name, "thread", f"创建线程 {ret}", args, ret
                ))
        elif name in WAIT_SYSCALLS:
            reaped_pid = _reaped_pid(name, args, ret)
            if reaped_pid is not None:
                summary.events.append(trace_line.event(
                    name, "reap", f"回收子进程 {reaped_pid}", args, ret, child_pid=reaped_pid
                ))
                if pid == main_pid and pid != "main" and reaped_pid in children:
                    children[reaped_pid] = True
                    preview.append(f"[PROCESS] pid={pid} {name}() 回收子进程 pid={reaped_pid}")
        elif not err_m and name in IO_ACTIONS and not ret.startswith("?"):
            kind = "write" if name in {"write", "writev"} else "io"
            detail = IO_ACTIONS[name]
            if name in {"read", "readv"} and ret == "0":
                detail = "读取到文件结束（EOF）"
            summary.events.append(trace_line.event(name, kind, detail, args, ret, started_id=started_id))
        elif not err_m and name == "execve" and ret == "0":
            summary.events.append(trace_line.event(name, "exec", "加载程序", args, ret))

    for call in unfinished.values():
        if call.name in KEY_SYSCALLS:
            counts[call.name] += 1
    blocked_calls = {**interrupted, **unfinished}
    summary.syscall_counts = dict(counts.most_common(15))
    summary.unfinished_tail = [
        {"pid": pid, "syscall": call.name, "args": call.args[:120]}
        for pid, call in list(blocked_calls.items())[-10:]
    ]
    summary.main_pid = main_pid
    for call in blocked_calls.values():
        summary.events.append(call.line.event(
            call.name, "blocked", f"在 {call.name} 调用中等待", call.args
        ))
    summary.events.sort(key=lambda event: int(event["id"].removeprefix("trace-")))
    timeline = summary.events
    if len(timeline) > MAX_TIMELINE_EVENTS:
        half = MAX_TIMELINE_EVENTS // 2
        timeline = timeline[:half] + timeline[-half:]
        summary.timeline_truncated = True
    summary.timeline = [timeline_entry(event) for event in timeline]
    summary.key_events_preview = list(preview)
    summary.process_lifecycle = {
        "tracked": main_pid not in (None, "main") and not lifecycle_truncated,
        "child_pids": list(children),
        "reaped_child_pids": [pid for pid, reaped in children.items() if reaped],
    }

    # 4. 确定性规则诊断标签
    tags: list[str] = []
    if "SIGSEGV" in seen_signals:
        tags.append("MEMORY_SEGFAULT")
    if "SIGABRT" in seen_signals:
        tags.append("MEMORY_ABORT_OR_ASSERT_FAIL")
    if "SIGPIPE" in seen_signals:
        tags.append("BROKEN_PIPE_SIGNAL")

    if timed_out:
        tags.append("EXECUTION_TIMEOUT")
        unf_names = {call.name for call in blocked_calls.values()}
        if any(is_futex_wait(call.name, call.args) for call in blocked_calls.values()):
            tags.append("FUTEX_WAIT_TIMEOUT")
        if unf_names & {"read", "write"}:
            tags.append("POSSIBLE_PIPE_OR_IO_BLOCKING")
        if unf_names & WAIT_SYSCALLS:
            tags.append("PROCESS_WAIT_TIMEOUT")

    if failed_errnos & {"EACCES", "EPERM", "ENOENT"}:
        tags.append("FILE_ACCESS_OR_PATH_ERROR")
    if failed_errnos & {"ENOMEM", "EMFILE", "EAGAIN"}:
        tags.append("RESOURCE_LIMIT_EXCEEDED")
    if "EPIPE" in failed_errnos:
        tags.append("BROKEN_PIPE_WRITE")

    if not lifecycle_truncated and children and not all(children.values()):
        tags.append("POSSIBLE_UNREAPED_CHILD_PROCESS")

    if exit_code != 0 and not tags:
        tags.append("NON_ZERO_EXIT")

    summary.diagnostic_tags = tags
    return summary
