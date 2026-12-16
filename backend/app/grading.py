from __future__ import annotations

import ast
import re
from dataclasses import dataclass
from typing import Literal

from .problems import LabCase, OSProblem
from .strace_parser import TraceSummary


FD_ARGUMENT = re.compile(r"^(\d+)(?:<[^>]*>)?(?:,|$)")
PIPE_ARGUMENT = re.compile(r"^\[(\d+)(?:<[^>]*>)?,\s*(\d+)(?:<[^>]*>)?\]")
RESET_OFFSET = re.compile(r"^[^,]+,\s*0,\s*SEEK_SET$")
POSITIVE_READ_SIZE = re.compile(r",\s*[1-9]\d*$")
DEMO_FILE_PATHS = {'"/work/demo.txt"', '"demo.txt"', '"./demo.txt"'}
STRACE_STRING = r'"(?:[^"\\]|\\.)*"'
WRITE_BUFFER = re.compile(rf"^[^,]+,\s*(?P<data>{STRACE_STRING})(?P<shortened>\.\.\.)?,")
IOVEC_BUFFER = re.compile(rf"\{{iov_base=(?P<data>{STRACE_STRING})(?P<shortened>\.\.\.)?,\s*iov_len=\d+\}}")


@dataclass(frozen=True)
class GradingCheck:
    id: str
    label: str
    outcome: Literal["passed", "failed", "unavailable"]
    evidence_ids: tuple[str, ...] = ()


def _checked(
    check_id: str, label: str, condition: bool, evidence_ids: tuple[str, ...] = ()
) -> GradingCheck:
    return GradingCheck(check_id, label, "passed" if condition else "failed", evidence_ids)


def _event_ids(events: list[dict[str, str]]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(event["id"] for event in events[:8]))


def _matches_fd(event: dict[str, str], syscall: str, fd: str) -> bool:
    if event["syscall"] != syscall:
        return False
    match = FD_ARGUMENT.match(event["args"])
    return match is not None and match.group(1) == fd


def _result_bytes(event: dict[str, str]) -> int:
    result = event["result"]
    return int(result) if result.isdecimal() else 0


def _written_bytes(event: dict[str, str]) -> bytes | None:
    remaining = _result_bytes(event)
    buffers = WRITE_BUFFER.finditer(event["args"]) if event["syscall"] == "write" else IOVEC_BUFFER.finditer(event["args"])
    payload = bytearray()
    for buffer in buffers:
        try:
            chunk = ast.literal_eval("b" + buffer.group("data"))
        except (ValueError, SyntaxError):
            return None
        payload.extend(chunk[:remaining])
        remaining -= min(len(chunk), remaining)
        if not remaining:
            return bytes(payload)
        if buffer.group("shortened"):
            break
    return None


def _stdout_matches(events: list[dict[str, str]], marker: str) -> bool:
    payloads = [_written_bytes(event) for event in events]
    if not payloads or any(part is None for part in payloads):
        return False
    observed = b"".join(part for part in payloads if part is not None)
    normalized = observed.replace(b"\r\n", b"\n")
    return normalized.rstrip(b"\n") == marker.encode("ascii")


def _process_order_check(trace: TraceSummary, children: set[str], expected: str) -> GradingCheck:
    label = "子进程先写入输出，父进程回收同一子进程后再写入输出"
    child_marker, parent_marker = expected.split("\n")
    stdout_events = [
        event for event in trace.events if event["kind"] == "write" and _result_bytes(event)
        and _matches_fd(event, event["syscall"], "1")
    ]
    parent_writes = [event for event in stdout_events if event["pid"] == trace.main_pid]
    reaps = [
        event for event in trace.events if event["kind"] == "reap" and event["pid"] == trace.main_pid
        and event.get("child_pid") in children
    ]
    related = [event for event in stdout_events if event["pid"] in children]
    if _stdout_matches(parent_writes, parent_marker):
        for reap in reaps:
            wait_line = int(reap["id"].removeprefix("trace-"))
            if any(int(event.get("started_id", event["id"]).removeprefix("trace-")) <= wait_line
                   for event in parent_writes):
                continue
            child_writes = [event for event in related if event["pid"] == reap["child_pid"]]
            if (all(int(event["id"].removeprefix("trace-")) < wait_line for event in child_writes)
                    and _stdout_matches(child_writes, child_marker)):
                evidence = [child_writes[0], child_writes[-1], reap, parent_writes[0], parent_writes[-1]]
                return _checked("process_output_order", label, True, _event_ids(evidence))
    return _checked("process_output_order", label, False, _event_ids(related + reaps + parent_writes))


def _read_to_eof(
    events: list[dict[str, str]], fd: str, expected_bytes: int
) -> dict[str, str] | None:
    total_bytes = 0
    for event in events:
        if not _matches_fd(event, "read", fd):
            continue
        if event["result"] == "0" and POSITIVE_READ_SIZE.search(event["args"]):
            return event if total_bytes == expected_bytes else None
        total_bytes += _result_bytes(event)
    return None


def _find_close(events: list[dict[str, str]], fd: str) -> int:
    return next(
        (index for index, event in enumerate(events)
         if _matches_fd(event, "close", fd) and event["result"] == "0"),
        len(events),
    )


def _valid_demo_file_open(event: dict[str, str]) -> bool:
    if event["syscall"] not in {"open", "openat"} or not event["result"].isdecimal():
        return False
    args = [arg.strip() for arg in event["args"].split(",")]
    if event["syscall"] == "openat":
        if args[0] != "AT_FDCWD" and args[1:2] != ['"/work/demo.txt"']:
            return False
        args = args[1:]
    if len(args) != 3 or args[0] not in DEMO_FILE_PATHS:
        return False
    return {"O_RDWR", "O_CREAT", "O_TRUNC"}.issubset(args[1].split("|"))


def _file_checks(trace: TraceSummary, expected_bytes: int) -> list[GradingCheck]:
    main_events = [event for event in trace.events if event["pid"] == trace.main_pid]
    open_event = close_event = None
    transfer_events: list[dict[str, str]] = []
    for index, event in enumerate(main_events):
        if not _valid_demo_file_open(event):
            continue
        open_event = event
        fd = event["result"]
        subsequent = main_events[index + 1:]
        close_index = _find_close(subsequent, fd)
        if close_index < len(subsequent) and not transfer_events:
            close_event = subsequent[close_index]
        bytes_written = 0
        for offset, operation in enumerate(subsequent[:close_index]):
            if _matches_fd(operation, "write", fd):
                bytes_written += _result_bytes(operation)
            if not _matches_fd(operation, "lseek", fd) or not RESET_OFFSET.match(operation["args"]):
                continue
            if operation["result"] != "0" or bytes_written != expected_bytes:
                continue
            eof = _read_to_eof(subsequent[offset + 1:close_index], fd, expected_bytes)
            if eof is not None:
                transfer_events = [operation, eof]
                if close_index < len(subsequent):
                    return _file_outcomes(event, transfer_events, subsequent[close_index])
                close_event = None
    # A transfer and a close must belong to the same opening.
    return _file_outcomes(open_event, transfer_events, close_event)


def _file_outcomes(
    opened: dict[str, str] | None, transferred: list[dict[str, str]], closed: dict[str, str] | None
) -> list[GradingCheck]:
    return [
        _checked("file_opened", "以读写模式创建并截断实验文件", opened is not None, _event_ids([opened] if opened else [])),
        _checked("file_round_trip", "写入文件、将偏移归零并读到 EOF", bool(transferred), _event_ids(transferred)),
        _checked("file_closed", "关闭实验文件描述符", closed is not None, _event_ids([closed] if closed else [])),
    ]


def _pipe_checks(trace: TraceSummary, expected_bytes: int) -> list[GradingCheck]:
    main_events = [event for event in trace.events if event["pid"] == trace.main_pid]
    children = set(trace.process_lifecycle["child_pids"])
    pipe_event = None
    transfer_events: list[dict[str, str]] = []
    close_events: list[dict[str, str]] = []
    for pipe_index, event in enumerate(main_events):
        if event["syscall"] not in {"pipe", "pipe2"} or event["result"] != "0":
            continue
        pipe = PIPE_ARGUMENT.match(event["args"])
        if not pipe:
            continue
        pipe_event = event
        reader_fd, writer_fd = pipe.groups()
        subsequent = main_events[pipe_index + 1:]
        parent_reader_close = _find_close(subsequent, reader_fd)
        for spawn_index, spawn in enumerate(subsequent):
            child_pid = spawn.get("child_pid")
            if spawn["kind"] != "spawn" or child_pid not in children:
                continue
            if parent_reader_close < spawn_index or _find_close(subsequent[:spawn_index], writer_fd) < spawn_index:
                continue
            parent_events = subsequent[spawn_index + 1:]
            parent_writer_close = _find_close(parent_events, writer_fd)
            bytes_written = sum(
                _result_bytes(operation) for operation in parent_events[:parent_writer_close]
                if _matches_fd(operation, "write", writer_fd)
            )
            child_events = [operation for operation in trace.events if operation["pid"] == child_pid]
            child_writer_close = _find_close(child_events, writer_fd)
            child_reader_close = _find_close(child_events, reader_fd)
            read_eof = _read_to_eof(
                child_events[child_writer_close + 1:child_reader_close], reader_fd, expected_bytes
            )
            all_closed = (
                parent_reader_close < len(subsequent)
                and parent_writer_close < len(parent_events)
                and child_writer_close < len(child_events)
                and child_reader_close < len(child_events)
            )
            if bytes_written == expected_bytes and read_eof is not None:
                transfer_events = [read_eof]
                if all_closed:
                    return _pipe_outcomes(event, transfer_events, [
                        subsequent[parent_reader_close], parent_events[parent_writer_close],
                        child_events[child_writer_close], child_events[child_reader_close],
                    ])
                close_events = []
            elif all_closed and not transfer_events:
                close_events = [
                    subsequent[parent_reader_close], parent_events[parent_writer_close],
                    child_events[child_writer_close], child_events[child_reader_close],
                ]
    return _pipe_outcomes(pipe_event, transfer_events, close_events)


def _pipe_outcomes(
    opened: dict[str, str] | None, transferred: list[dict[str, str]], closed: list[dict[str, str]]
) -> list[GradingCheck]:
    return [
        _checked("pipe_created", "父进程创建匿名管道", opened is not None, _event_ids([opened] if opened else [])),
        _checked("pipe_reached_eof", "父进程写入消息，子进程从管道读到 EOF", bool(transferred), _event_ids(transferred)),
        _checked("pipe_ends_closed", "父子进程关闭各自持有的两个管道端点", bool(closed), _event_ids(closed)),
    ]


def grade_submission(
    problem: OSProblem, run_status: str, stdout: str, trace: TraceSummary, case: LabCase | None = None
) -> tuple[str, list[GradingCheck]]:
    if run_status != "OK":
        return run_status, []

    expected_stdout = case.expected_stdout if case else problem.expected_stdout
    actual = stdout.replace("\r\n", "\n").rstrip("\n")
    expected = expected_stdout.replace("\r\n", "\n").rstrip("\n")
    checks = [_checked("stdout", "标准输出符合题目要求", actual == expected)]
    if problem.requires_child_reaping:
        lifecycle = trace.process_lifecycle
        if not lifecycle["tracked"]:
            checks.extend([
                GradingCheck("child_created", "主进程创建子进程", "unavailable"),
                GradingCheck("children_reaped", "主进程回收所有直接子进程", "unavailable"),
            ])
            if problem.id == "proc_fork_wait":
                checks.append(GradingCheck("process_output_order", "父子进程输出与回收顺序", "unavailable"))
            return "TRACE_ERROR", checks

        children = set(lifecycle["child_pids"])
        reaped = set(lifecycle["reaped_child_pids"])
        checks.extend([
            _checked("child_created", "主进程创建子进程", bool(children)),
            _checked(
                "children_reaped",
                "主进程回收所有直接子进程",
                bool(children) and children <= reaped,
            ),
        ])
        if problem.id == "proc_fork_wait":
            checks.append(_process_order_check(trace, children, expected))

    if problem.id in {"thread_mutex_sync", "thread_lock_order"}:
        label = "主线程成功创建两个工作线程"
        if not trace.events or trace.main_pid is None:
            checks.append(GradingCheck("worker_threads_started", label, "unavailable"))
            return "TRACE_ERROR", checks
        thread_events = [
            event for event in trace.events if event["pid"] == trace.main_pid
            and event["kind"] == "thread" and event["result"].isdecimal() and event["result"] != "0"
        ]
        thread_ids = {event["result"] for event in thread_events}
        checks.append(_checked("worker_threads_started", label, len(thread_ids) == 2, _event_ids(thread_events)))

    io_check = {"fs_fd_rw": _file_checks, "ipc_pipe_comm": _pipe_checks}.get(problem.id)
    if io_check:
        if not trace.events or trace.main_pid is None:
            checks.append(GradingCheck("io_trace", "取得文件描述符观测记录", "unavailable"))
            return "TRACE_ERROR", checks
        stdin_data = case.stdin_data if case else problem.stdin_data
        payload = stdin_data.removesuffix("\n")
        checks.extend(io_check(trace, len(payload.encode("utf-8"))))

    return ("PASSED" if all(check.outcome == "passed" for check in checks) else "FAILED"), checks
