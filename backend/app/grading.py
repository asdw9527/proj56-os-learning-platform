from __future__ import annotations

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


@dataclass(frozen=True)
class GradingCheck:
    id: str
    label: str
    outcome: Literal["passed", "failed", "unavailable"]


def _checked(check_id: str, label: str, condition: bool) -> GradingCheck:
    return GradingCheck(check_id, label, "passed" if condition else "failed")


def _matches_fd(event: dict[str, str], syscall: str, fd: str) -> bool:
    if event["syscall"] != syscall:
        return False
    match = FD_ARGUMENT.match(event["args"])
    return match is not None and match.group(1) == fd


def _result_bytes(event: dict[str, str]) -> int:
    result = event["result"]
    return int(result) if result.isdecimal() else 0


def _reads_through_eof(events: list[dict[str, str]], fd: str, expected_bytes: int) -> bool:
    total_bytes = 0
    for event in events:
        if not _matches_fd(event, "read", fd):
            continue
        if event["result"] == "0" and POSITIVE_READ_SIZE.search(event["args"]):
            return total_bytes == expected_bytes
        total_bytes += _result_bytes(event)
    return False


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
    file_opened = file_transferred = file_closed = False
    for index, event in enumerate(main_events):
        if not _valid_demo_file_open(event):
            continue
        file_opened = True
        fd = event["result"]
        subsequent = main_events[index + 1:]
        close_index = _find_close(subsequent, fd)
        if close_index < len(subsequent):
            file_closed = True
        bytes_written = 0
        for offset, operation in enumerate(subsequent[:close_index]):
            if _matches_fd(operation, "write", fd):
                bytes_written += _result_bytes(operation)
            if not _matches_fd(operation, "lseek", fd) or not RESET_OFFSET.match(operation["args"]):
                continue
            if operation["result"] != "0" or bytes_written != expected_bytes:
                continue
            if _reads_through_eof(subsequent[offset + 1:close_index], fd, expected_bytes):
                file_transferred = True
                if close_index < len(subsequent):
                    return _file_outcomes(True, True, True)
    # A transfer and a close must belong to the same opening.
    return _file_outcomes(file_opened, file_transferred, file_closed and not file_transferred)


def _file_outcomes(opened: bool, transferred: bool, closed: bool) -> list[GradingCheck]:
    return [
        _checked("file_opened", "以读写模式创建并截断实验文件", opened),
        _checked("file_round_trip", "写入文件、将偏移归零并读到 EOF", transferred),
        _checked("file_closed", "关闭实验文件描述符", closed),
    ]


def _pipe_checks(trace: TraceSummary, expected_bytes: int) -> list[GradingCheck]:
    main_events = [event for event in trace.events if event["pid"] == trace.main_pid]
    children = set(trace.process_lifecycle["child_pids"])
    opened = transferred = ends_closed = False
    for pipe_index, event in enumerate(main_events):
        if event["syscall"] not in {"pipe", "pipe2"} or event["result"] != "0":
            continue
        pipe = PIPE_ARGUMENT.match(event["args"])
        if not pipe:
            continue
        opened = True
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
            read_eof = _reads_through_eof(
                child_events[child_writer_close + 1:child_reader_close], reader_fd, expected_bytes
            )
            all_closed = (
                parent_reader_close < len(subsequent)
                and parent_writer_close < len(parent_events)
                and child_writer_close < len(child_events)
                and child_reader_close < len(child_events)
            )
            if bytes_written == expected_bytes and read_eof:
                transferred = True
                if all_closed:
                    return _pipe_outcomes(True, True, True)
            if all_closed:
                ends_closed = True
    return _pipe_outcomes(opened, transferred, ends_closed and not transferred)


def _pipe_outcomes(opened: bool, transferred: bool, closed: bool) -> list[GradingCheck]:
    return [
        _checked("pipe_created", "父进程创建匿名管道", opened),
        _checked("pipe_reached_eof", "父进程写入消息，子进程从管道读到 EOF", transferred),
        _checked("pipe_ends_closed", "父子进程关闭各自持有的两个管道端点", closed),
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
            return "TRACE_ERROR", checks

        children = set(lifecycle["child_pids"])
        reaped = set(lifecycle["reaped_child_pids"])
        checks.extend([
            GradingCheck("child_created", "主进程创建子进程", "passed" if children else "failed"),
            GradingCheck(
                "children_reaped",
                "主进程回收所有直接子进程",
                "passed" if children and children <= reaped else "failed",
            ),
        ])

    io_check = {"fs_fd_rw": _file_checks, "ipc_pipe_comm": _pipe_checks}.get(problem.id)
    if io_check:
        if not trace.events or trace.main_pid is None:
            checks.append(GradingCheck("io_trace", "取得文件描述符观测记录", "unavailable"))
            return "TRACE_ERROR", checks
        stdin_data = case.stdin_data if case else problem.stdin_data
        payload = stdin_data.removesuffix("\n")
        checks.extend(io_check(trace, len(payload.encode("utf-8"))))

    return ("PASSED" if all(check.outcome == "passed" for check in checks) else "FAILED"), checks
