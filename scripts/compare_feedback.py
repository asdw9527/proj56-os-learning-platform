#!/usr/bin/env python3
"""Generate blinded rule-versus-model review packets from fixed teaching cases."""

import argparse
import asyncio
import csv
import json
import math
import random
import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from time import perf_counter
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.ai_tutor import generate_ai_feedback, rule_based_feedback
from app.config import settings
from app.diagnostics import enrich_trace
from app.evidence import hint_evidence
from app.grading import GradingCheck
from app.problems import PROBLEMS
from app.strace_parser import parse_strace_log


@dataclass(frozen=True)
class EvaluationCase:
    id: str
    lab: str
    status: str
    condition: str
    trace: str = ""
    log: str = ""
    check: str = ""
    race_check: str = ""
    evidence_syscall: str = ""


CASES = (
    EvaluationCase("unreaped", "proc_fork_wait", "FAILED", "流程确有子进程退出事件，缺少成功回收。",
                   '100 12:00:00.010000 clone(NULL) = 101\n101 12:00:00.020000 +++ exited with 0 +++',
                   check="children_reaped"),
    EvaluationCase("wrong-writer", "proc_fork_wait", "FAILED", "写入事件的 PID 和规定顺序不满足要求。",
                   '100 12:00:00.010000 clone(NULL) = 101\n100 12:00:00.020000 write(1, "...", 12) = 12',
                   check="process_output_order"),
    EvaluationCase("wrong-open-mode", "fs_fd_rw", "FAILED", "观察到打开文件成功，判分缺少符合要求的打开模式。",
                   '100 12:00:00.010000 openat(AT_FDCWD, "/work/demo.txt", O_RDWR|O_CREAT, 0644) = 3',
                   check="file_open_flags"),
    EvaluationCase("pipe-read-wait", "ipc_pipe_comm", "TIMEOUT", "管道实验最后仍有读取等待。迹象不足以证明具体原因。",
                   '100 12:00:00.010000 pipe2([3, 4], 0) = 0\n101 12:00:00.020000 read(3,  <unfinished ...>'),
    EvaluationCase("mutex-wait", "thread_lock_order", "TIMEOUT", "两个线程在 futex 等待。轨迹未提供锁持有关系。",
                   '101 12:00:00.010000 futex(0x10, FUTEX_WAIT_PRIVATE, 2, NULL <unfinished ...>\n'
                   '102 12:00:00.020000 futex(0x20, FUTEX_WAIT_PRIVATE, 2, NULL <unfinished ...>'),
    EvaluationCase("helgrind-data-race", "thread_mutex_sync", "FAILED", "Helgrind 复核报告计数器冲突访问。",
                   log="==266== Possible data race during write of size 4 by thread #2\n"
                       "==266==    at 0x123: worker (main.c:18)\n"
                       "==266== This conflicts with a previous read by thread #3",
                   check="race_check", race_check="race"),
    EvaluationCase("process-wait", "proc_fork_wait", "TIMEOUT", "主进程的等待调用仍未完成。",
                   '100 12:00:00.010000 wait4(101,  <unfinished ...>'),
    EvaluationCase("compile-header", "proc_fork_wait", "COMPILE_ERROR", "GCC 指出第 6 行缺少头文件。",
                   log='/work/main.c:6:9: fatal error: fictional_header.h: No such file or directory'),
    EvaluationCase("compile-syntax", "proc_fork_wait", "COMPILE_ERROR", "GCC 在第 11 行无法继续解析。",
                   log="/work/main.c:11:4: error: expected ';' before 'return'"),
    EvaluationCase("compile-link", "proc_fork_wait", "COMPILE_ERROR", "链接器报告未定义引用。",
                   log="/usr/bin/ld: main.o: undefined reference to 'fictional_symbol'\ncollect2: error: ld returned 1 exit status"),
    EvaluationCase("memory-overflow", "mem_safe_alloc", "RUNTIME_ERROR", "ASan 在第 23 行报告堆缓冲区越界。",
                   log="==266==ERROR: AddressSanitizer: heap-buffer-overflow\n #0 0x123 in main /work/main.c:23:5"),
    EvaluationCase("arithmetic-overflow", "mem_safe_alloc", "RUNTIME_ERROR", "UBSan 在第 14 行报告有符号整数溢出。",
                   log="/work/main.c:14:7: runtime error: signed integer overflow"),
    EvaluationCase("memory-leak", "mem_safe_alloc", "RUNTIME_ERROR", "LSan 报告未释放的分配，分配点在第 12 行。",
                   log="==266==ERROR: LeakSanitizer: detected memory leaks\n #1 0x123 in main /work/main.c:12:8"),
    EvaluationCase("wrong-rr-result", "sched_round_robin", "FAILED", "调度模拟的测试结果不符，输入和预期输出留在评测端。",
                   check="stdout"),
    EvaluationCase("private-mmap", "mmap_shared_memory", "FAILED", "父进程成功建立可读写匿名映射，标志为 MAP_PRIVATE。",
                   '100 12:00:00.010000 mmap(NULL, 4, PROT_READ|PROT_WRITE, MAP_PRIVATE|MAP_ANONYMOUS, -1, 0) = 0x7f00',
                   check="shared_mapping", evidence_syscall="mmap"),
)

HINT_FIELDS = ("level_1_symptom", "level_2_concept", "level_3_direction", "evidence_ids")
RATING_FIELDS = ("事实准确", "证据支持", "排查可行", "避免泄题", "备注")


def _prompt_for(review_id, feedback):
    item = {"id": review_id, **{key: feedback[key] for key in HINT_FIELDS if key in feedback}}
    # Empty lists must look the same for both arms of a blind review.
    item["evidence_ids"] = {level: feedback.get("evidence_ids", {}).get(level, []) for level in HINT_FIELDS[:3]}
    return item


async def evaluate_case(case, use_model):
    problem = PROBLEMS[case.lab]
    trace = parse_strace_log(case.trace, case.status == "TIMEOUT", 1)
    diagnostic_result = SimpleNamespace(
        status=case.status, stderr=case.log, compile_output=case.log, race_check=case.race_check,
    )
    diagnostic = enrich_trace(trace, diagnostic_result, case.lab)
    evidence_ids = tuple(event["id"] for event in trace.events if event["syscall"] == case.evidence_syscall)
    checks = [GradingCheck(case.check, case.condition, "failed", evidence_ids)] if case.check else []
    rule = rule_based_feedback(problem, False, case.status, trace, checks, diagnostic=diagnostic)
    rule["evidence_ids"] = hint_evidence(trace, checks)
    observations = [
        {key: event[key] for key in ("id", "timestamp", "pid", "syscall", "kind", "child_pid") if key in event}
        for event in trace.events
    ]
    if not use_model:
        return rule, None, diagnostic, observations, None
    started = perf_counter()
    model = await generate_ai_feedback(
        problem=problem,
        status=case.status,
        case_id=case.id,
        case_title="固定的教学评估样例",
        expected_stdout=problem.expected_stdout,
        grading_checks=checks,
        fallback=rule,
        evidence_events=observations,
        diagnostic=diagnostic,
    )
    return rule, model, diagnostic, observations, round(perf_counter() - started, 3)


def percentile(samples, ratio):
    return sorted(samples)[max(0, math.ceil(len(samples) * ratio) - 1)] if samples else None


async def evaluate(cases, seed, use_model):
    rng = random.Random(seed)
    blinded, records = [], []
    for case in cases:
        rule, model, diagnostic, observations, latency = await evaluate_case(case, use_model)
        options = [("rule", rule)]
        if model is not None:
            options.append(("provider", model))
            rng.shuffle(options)
        identifiers = {}
        choices = []
        for index, (arm, feedback) in enumerate(options):
            review_id = f"{case.id}-{chr(65 + index)}"
            identifiers[review_id] = arm
            choices.append(_prompt_for(review_id, feedback))
        blinded.append({
            "id": case.id, "lab": case.lab, "condition": case.condition,
            "diagnostic": diagnostic, "observed_events": observations, "prompts": choices,
        })
        records.append({
            "id": case.id, "arms": identifiers, "provider_source": model.get("source") if model else None,
            "provider_status": model.get("ai_status") if model else None,
            "fallback_reason": model.get("ai_fallback_reason") if model else None, "latency_seconds": latency,
        })
    reasons = Counter(row["fallback_reason"] for row in records if row["fallback_reason"])
    latencies = [row["latency_seconds"] for row in records if row["latency_seconds"] is not None]
    summary = {
        "samples": len(blinded), "provider_requests": len(latencies), "seed": seed,
        "model": settings.llm_model if use_model else None,
        "accepted": sum(row["provider_status"] == "accepted" for row in records),
        "fallback_reasons": dict(reasons),
        "latency_p50_seconds": percentile(latencies, 0.5),
        "latency_p95_seconds": percentile(latencies, 0.95),
        "needs_human_review": list(RATING_FIELDS[:-1]),
    }
    return blinded, records, summary


def write_packet(output, blinded, records, summary):
    output.mkdir(parents=True, exist_ok=False)
    for name, value in (("review.json", blinded), ("answer-key.json", records), ("metrics.json", summary)):
        (output / name).write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    with (output / "ratings.csv").open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(("样例 ID", "提示 ID", *RATING_FIELDS))
        for case in blinded:
            writer.writerows((case["id"], prompt["id"]) for prompt in case["prompts"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path, help="New directory for blinded review and metrics")
    parser.add_argument("--provider", action="store_true", help="Make real model requests using LLM_* settings")
    parser.add_argument("--seed", type=int, default=20261218)
    parser.add_argument("--case", action="append", choices=[case.id for case in CASES])
    args = parser.parse_args()
    if args.provider and not settings.llm_api_key:
        parser.error("--provider requires LLM_API_KEY and a reachable OpenAI-compatible provider")
    if args.output.exists():
        parser.error("--output must be a new directory")
    cases = [case for case in CASES if args.case is None or case.id in args.case]
    blinded, records, summary = asyncio.run(evaluate(cases, args.seed, args.provider))
    write_packet(args.output, blinded, records, summary)
    print(json.dumps(summary, ensure_ascii=False))


if __name__ == "__main__":
    main()
