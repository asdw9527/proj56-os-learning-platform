from __future__ import annotations

import json
import re
from dataclasses import asdict

import httpx

from .config import settings
from .grading import GradingCheck
from .problems import OSProblem
from .strace_parser import TraceSummary

SYSTEM_PROMPT = """你是一名操作系统课程助教。测试事实和规则已由平台提供。
保留规则中的事实边界。一次 futex 等待或超时只能当作线索，不得描述为已证实的死锁。
返回一个 JSON 对象，包含 level_2_concept（一段讲清相关原理的中文）、
level_3_direction（一段启发学生自己检查的中文）和 evidence_ids（以这两个层级为键的对象）。
每层证据 ID 必须从该层的已知 ID 中选择。只有当层级无候选 ID 时才能返回空数组。
可以引用系统调用名称。不要复述隐藏用例输出、给出实现代码、完整算法步骤或直接可提交的答案。
"""
MODEL_LEVELS = ("level_2_concept", "level_3_direction")
CODE_OUTPUT = re.compile(r"""[{};]|`|~~~|#\s*include|\b(?:int|void)\s+main\s*\(""")


def rule_based_feedback(
    problem: OSProblem,
    passed: bool,
    status: str,
    trace_summary: TraceSummary,
    grading_checks: list[GradingCheck],
) -> dict:
    if status in {"SANDBOX_ERROR", "TRACE_ERROR"}:
        return {
            "source": "rule_fallback",
            "level_1_symptom": "评测服务未取得完成本次判分所需的运行证据。",
            "level_2_concept": "行为检查需要足够完整的系统调用轨迹。",
            "level_3_direction": "请重试一次。如果仍然失败，请将提交编号和错误信息交给平台维护者。",
        }

    lifecycle = trace_summary.process_lifecycle
    failed_checks = {check.id for check in grading_checks if check.outcome == "failed"}
    if "child_created" in failed_checks:
        return {
            "source": "rule_fallback",
            "level_1_symptom": "轨迹中没有主进程成功创建子进程的记录。",
            "level_2_concept": "父、子进程各自执行，真正创建子进程后才会看到新的 PID。",
            "level_3_direction": "查看进程创建调用的返回值，确认父、子进程分别进入了什么分支。",
        }
    if "children_reaped" in failed_checks:
        missing = [pid for pid in lifecycle["child_pids"] if pid not in lifecycle["reaped_child_pids"]]
        return {
            "source": "rule_fallback",
            "level_1_symptom": f"轨迹显示已创建子进程 {', '.join(missing)}，但未观察到父进程成功回收。",
            "level_2_concept": "子进程结束后，父进程通常需要用等待类调用读取其退出状态并完成回收。",
            "level_3_direction": "查看创建事件和等待事件的返回 PID，检查父进程是否在退出前等到了这些子进程。",
        }
    if "process_output_order" in failed_checks:
        return {
            "source": "rule_fallback",
            "level_1_symptom": "运行轨迹中的标准输出写入顺序或写入进程不符合题目要求。",
            "level_2_concept": "父子进程都可以写入标准输出。标准 I/O 缓冲会影响数据实际写入的时刻。",
            "level_3_direction": "按 PID 核对回收事件前后的写入，检查父子分支和缓冲区刷新的时机。",
        }
    if "file_opened" in failed_checks or "file_round_trip" in failed_checks or "file_closed" in failed_checks:
        return {
            "source": "rule_fallback",
            "level_1_symptom": "没有观察到完整的文件操作。测试结果列出了缺失的检查。",
            "level_2_concept": "写入会推进文件偏移。重置偏移后，从同一个描述符读取，直到 read 返回 0。",
            "level_3_direction": "记下打开文件返回的描述符，在时间线中核对对应的写入、偏移重置、读取和关闭。",
        }
    if "pipe_created" in failed_checks or "pipe_reached_eof" in failed_checks or "pipe_ends_closed" in failed_checks:
        return {
            "source": "rule_fallback",
            "level_1_symptom": "没有观察到完整的管道传输。测试结果列出了缺失的检查。",
            "level_2_concept": "父子进程分别持有管道端点。关闭所有写端后，读端才能读到 EOF。",
            "level_3_direction": "在时间线中找到 pipe 返回的两个描述符，按 PID 检查写入、读到 EOF 和关闭的顺序。",
        }
    if passed:
        return {
            "source": "rule_fallback",
            "level_1_symptom": "本题配置的判分检查全部通过。",
            "level_2_concept": (
                "创建调用返回的子进程 PID 与等待调用返回的 PID 对应。"
                if problem.requires_child_reaping else "每项通过的条件可以在测试结果中查看。"
            ),
            "level_3_direction": "查看上方判分依据和关键轨迹，核对程序的实际执行结果。",
        }

    tags = set(trace_summary.diagnostic_tags)
    if status == "COMPILE_ERROR":
        return {
            "source": "rule_fallback",
            "level_1_symptom": "代码在 gcc 编译阶段失败，尚未进入运行时观测。",
            "level_2_concept": "C 语言系统编程需要正确引入对应 POSIX 头文件并匹配函数签名。",
            "level_3_direction": "先查看编译器报错的第一行，核对头文件（如 <unistd.h>、<pthread.h>、<fcntl.h>）与变量类型。",
            "encouragement": "先修好编译错误，我们马上就能看到运行时的系统调用轨迹！",
        }
    if "FUTEX_WAIT_TIMEOUT" in tags or "POSSIBLE_MUTEX_DEADLOCK" in tags:
        return {
            "source": "rule_fallback",
            "level_1_symptom": "程序运行超时，且 strace 末尾捕获到线程长期阻塞在 futex 系统调用未返回。",
            "level_2_concept": "futex 可用于互斥锁、条件变量或线程汇合。超时与未返回的调用提示存在阻塞，循环等待仍需锁持有关系来确认。",
            "level_3_direction": "按线程核对持有和申请锁的顺序，并检查是否有线程等待其他线程结束。",
        }
    if "PROCESS_WAIT_TIMEOUT" in tags:
        return {
            "source": "rule_fallback",
            "level_1_symptom": "运行超时，轨迹中有等待子进程结束的系统调用尚未完成。",
            "level_2_concept": "阻塞式等待需要等到满足条件的子进程状态变化。",
            "level_3_direction": "先确认父进程等待的 PID，再查看对应子进程是否仍在运行或等待 I/O。",
        }
    if "POSSIBLE_PIPE_OR_IO_BLOCKING" in tags:
        return {
            "source": "rule_fallback",
            "level_1_symptom": "程序运行超时，strace 显示进程阻塞在 read/write 系统调用上。",
            "level_2_concept": "管道缓冲区满且仍有读端打开时，阻塞式写入可能等待。所有读端关闭后，写入会触发 SIGPIPE，或在未被信号终止时返回 EPIPE。",
            "level_3_direction": "核对父子进程是否在 fork 后各自及时关闭了不使用的管道读端或写端。",
            "encouragement": "管道阻塞是 IPC 实验最经典的坑，检查完 close() 就能打通！",
        }
    if "MEMORY_SEGFAULT" in tags:
        return {
            "source": "rule_fallback",
            "level_1_symptom": "进程触发 SIGSEGV（段错误）异常终止。",
            "level_2_concept": "段错误源于访问了未映射的虚拟地址、空指针解引用、数组越界或访问已释放内存。",
            "level_3_direction": "检查 malloc 返回值、循环下标边界（是否为 <= n）以及 free 后是否仍有指针访问。",
            "encouragement": "定位到 SIGSEGV 就是成功的一半，逐行核对指针边界即可！",
        }
    if "FILE_ACCESS_OR_PATH_ERROR" in tags:
        return {
            "source": "rule_fallback",
            "level_1_symptom": "strace 捕获到文件类系统调用返回 EACCES/ENOENT 错误码。",
            "level_2_concept": "使用 O_CREAT 创建文件时必须提供合法权限位（如 0644）。本题的实验文件放在 /work 下。",
            "level_3_direction": "检查 open() 的路径是否位于 /work 下，以及是否遗漏了第三个权限参数。",
            "encouragement": "文件错误码已经指明了方向，修正路径和权限位再试一次！",
        }

    return {
        "source": "rule_fallback",
        "level_1_symptom": f"测试未通过（状态：{status}，诊断标签：{trace_summary.diagnostic_tags or ['无']}）。",
        "level_2_concept": f"请结合【{problem.category}】的核心语义，核对输出顺序、退出码及资源回收逻辑。",
        "level_3_direction": "对比预期输出与实际标准输出，结合右侧 strace 关键事件摘要检查系统调用是否按预期执行。",
        "encouragement": "已经很接近正确结果了，对照轨迹细节再微调一下！",
    }


def _validate_model_feedback(
    parsed: object, candidates: dict[str, list[str]], expected_stdout: str
) -> tuple[dict[str, str], dict[str, list[str]]]:
    if not isinstance(parsed, dict) or not isinstance(parsed.get("evidence_ids"), dict):
        raise ValueError("Invalid feedback object")
    hints, links = {}, {}
    for level in MODEL_LEVELS:
        value = parsed.get(level)
        ids = parsed["evidence_ids"].get(level)
        permitted = candidates.get(level, [])
        if not isinstance(value, str) or not 8 <= len(value.strip()) <= 240 or CODE_OUTPUT.search(value):
            raise ValueError("Invalid hint text")
        if expected_stdout and any(line in value for line in expected_stdout.splitlines() if len(line) >= 8):
            raise ValueError("Hint discloses expected output")
        if (not isinstance(ids, list) or len(ids) > 3
                or any(not isinstance(item, str) or item not in permitted for item in ids)
                or bool(ids) != bool(permitted)):
            raise ValueError("Invalid evidence references")
        hints[level] = value.strip()
        links[level] = list(dict.fromkeys(ids))
    return hints, links


async def generate_ai_feedback(
    *,
    problem: OSProblem,
    status: str,
    case_id: str,
    case_title: str,
    expected_stdout: str,
    grading_checks: list[GradingCheck],
    fallback: dict,
    evidence_events: list[dict],
) -> dict:
    if not settings.llm_api_key or status in {"PASSED", "SANDBOX_ERROR", "TRACE_ERROR"}:
        return fallback

    user_payload = {
        "problem_title": problem.title,
        "problem_category": problem.category,
        "case": {"id": case_id, "title": case_title},
        "status": status,
        "grading_checks": [asdict(check) for check in grading_checks],
        "observed_symptom": fallback["level_1_symptom"],
        "rule_concept": fallback["level_2_concept"],
        "rule_direction": fallback["level_3_direction"],
        "evidence_ids_by_level": fallback["evidence_ids"],
        "observed_events": [
            {key: event[key] for key in ("id", "timestamp", "pid", "syscall", "kind", "child_pid")
             if key in event}
            for event in evidence_events
        ],
    }

    url = f"{settings.llm_base_url.rstrip('/')}/chat/completions"
    headers = {"Authorization": f"Bearer {settings.llm_api_key}", "Content-Type": "application/json"}
    body = {
        "model": settings.llm_model,
        "temperature": 0.3,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": json.dumps(user_payload, ensure_ascii=False)},
        ],
    }

    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(settings.llm_timeout_sec), trust_env=False) as client:
            resp = await client.post(url, headers=headers, json=body)
            resp.raise_for_status()
            content = resp.json()["choices"][0]["message"]["content"]
            parsed = json.loads(content)
        hints, links = _validate_model_feedback(parsed, fallback["evidence_ids"], expected_stdout)
    except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError):
        return fallback
    return {
        "source": f"llm:{settings.llm_model}",
        "level_1_symptom": fallback["level_1_symptom"],
        **hints,
        "evidence_ids": {**fallback["evidence_ids"], **links},
    }
