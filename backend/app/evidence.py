from __future__ import annotations

from collections.abc import Collection, Iterable
from typing import TYPE_CHECKING

from .strace_parser import WAIT_SYSCALLS, TraceSummary, is_futex_wait, timeline_entry

if TYPE_CHECKING:
    from .grading import GradingCheck

HINT_LEVELS = ("level_1_symptom", "level_2_concept", "level_3_direction")
MAX_LINKS = 8


def unreaped_children(trace: TraceSummary) -> list[str]:
    lifecycle = trace.process_lifecycle
    if not lifecycle["tracked"]:
        return []
    reaped = set(lifecycle["reaped_child_pids"])
    return [pid for pid in lifecycle["child_pids"] if pid not in reaped]


def process_evidence(trace: TraceSummary, check_id: str, outcome: str) -> tuple[str, ...]:
    """Link observations for the same child PID as the process check."""
    if outcome == "unavailable" or not trace.process_lifecycle["tracked"]:
        return ()
    main_pid = trace.main_pid
    lifecycle = trace.process_lifecycle
    if check_id == "child_created":
        related = [
            event["id"] for event in trace.events
            if event["pid"] == main_pid and event["kind"] == "spawn"
        ]
        return tuple(related[:MAX_LINKS])
    if check_id != "children_reaped":
        return ()

    pids = unreaped_children(trace) if outcome == "failed" else lifecycle["child_pids"]
    ids: list[str] = []
    for child_pid in pids:
        # Look after the latest creation of this PID in case it was reused.
        spawned_at = next(
            (index for index in range(len(trace.events) - 1, -1, -1)
             if trace.events[index]["kind"] == "spawn"
             and trace.events[index]["pid"] == main_pid
             and trace.events[index].get("child_pid") == child_pid),
            None,
        )
        if spawned_at is None:
            continue
        spawn = trace.events[spawned_at]
        ids.append(spawn["id"])
        # vfork may finish after the child exits. Use its start when present.
        started_line = int(spawn.get("started_id", spawn["id"]).removeprefix("trace-"))
        for event in trace.events:
            if int(event["id"].removeprefix("trace-")) <= started_line:
                continue
            if event["kind"] == "exit" and event["pid"] == child_pid:
                ids.append(event["id"])
                if outcome == "failed":
                    break
            if outcome == "passed" and event["kind"] == "reap" and (
                event["pid"] == main_pid and event.get("child_pid") == child_pid
            ):
                ids.append(event["id"])
                break
        if len(ids) >= MAX_LINKS:
            break
    return tuple(ids[:MAX_LINKS])


def blocked_waits(trace: TraceSummary, syscall_names: Collection[str]) -> list[dict[str, str]]:
    futex_names = {"futex", "futex_time64"}
    return [
        event for event in trace.events
        if event["kind"] == "blocked"
        and (
            (event["syscall"] in syscall_names and event["syscall"] not in futex_names)
            or (futex_names.intersection(syscall_names) and is_futex_wait(event["syscall"], event["args"]))
        )
    ]


def grading_evidence(trace: TraceSummary, checks: Iterable[GradingCheck]) -> dict[str, list[str]]:
    valid_ids = {event["id"] for event in trace.events}
    by_check = {}
    for check in checks:
        if check.outcome == "unavailable":
            continue
        candidates = getattr(check, "evidence_ids", ()) or process_evidence(trace, check.id, check.outcome)
        ids = [event_id for event_id in dict.fromkeys(candidates) if event_id in valid_ids]
        if ids:
            by_check[check.id] = ids[:MAX_LINKS]
    return by_check


def hint_evidence(
    trace: TraceSummary,
    checks: Iterable[GradingCheck],
    *,
    check_ids: Collection[str] | None = None,
    syscall_names: Collection[str] | None = None,
) -> dict[str, list[str]]:
    """Select trace citations for a deterministic teaching hint."""
    check_list = list(checks)
    by_check = grading_evidence(trace, check_list)
    if check_ids is not None:
        ids = list(dict.fromkeys(
            event_id for check in check_list if check.id in check_ids
            for event_id in by_check.get(check.id, [])
        ))
    elif syscall_names is not None:
        ids = [event["id"] for event in blocked_waits(trace, syscall_names)]
    else:
        ids = next(
            (by_check[check.id] for check in check_list
             if check.outcome == "failed" and check.id in by_check),
            [],
        )
        if not ids:
            tags = set(trace.diagnostic_tags)
            for tag, possible_syscalls in (
                ("FUTEX_WAIT_TIMEOUT", {"futex"}),
                ("POSSIBLE_PIPE_OR_IO_BLOCKING", {"read", "write"}),
                ("PROCESS_WAIT_TIMEOUT", WAIT_SYSCALLS),
            ):
                if tag in tags:
                    ids = [event["id"] for event in blocked_waits(trace, possible_syscalls)]
                    if ids:
                        break
    return {level: ids[:MAX_LINKS] for level in HINT_LEVELS} if ids else {}


def timeline_with_evidence(
    trace: TraceSummary, *evidence_maps: dict[str, list[str]]
) -> list[dict[str, str]]:
    """Keep referenced observations available when the normal preview is capped."""
    cited_ids = {event_id for mapping in evidence_maps for ids in mapping.values() for event_id in ids}
    preview_ids = {event["id"] for event in trace.timeline}
    if cited_ids <= preview_ids:
        return trace.timeline
    kept_ids = cited_ids | preview_ids
    return [timeline_entry(event) for event in trace.events if event["id"] in kept_ids]
