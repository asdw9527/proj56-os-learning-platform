from __future__ import annotations

import json
from dataclasses import asdict

import httpx

from .config import settings
from .grading import GradingCheck
from .problems import OSProblem
from .strace_parser import TraceSummary

SYSTEM_PROMPT = """你是一名操作系统课程助教，负责根据学生的测试结果和 strace 系统调用观测摘要，提供启发式、分层级的诊断提示。
严格遵守以下教学原则：
1. 严禁直接给出完整的修复后代码或可直接复制的答案。
2. 必须结合 strace 观测到的真实系统调用、错误码或信号给出分析，不要凭空编造。
3. 严格返回 JSON 格式，包含以下 4 个字段：
   - "level_1_symptom": 一句话指出程序在运行时的异常现象及对应的系统调用/信号证据。
   - "level_2_concept": 解释该问题背后的操作系统核心机制（如进程回收、互斥锁顺序、虚拟内存越界、管道阻塞等）。
   - "level_3_direction": 给出 2-3 条具体的排查步骤或修改方向（只讲思路，不写完整代码）。
   - "encouragement": 一句简短的鼓励语。
"""


def _rule_based_fallback(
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
    if "POSSIBLE_MUTEX_DEADLOCK" in tags:
        return {
            "source": "rule_fallback",
            "level_1_symptom": "程序运行超时，且 strace 末尾捕获到线程长期阻塞在 futex 系统调用未返回。",
            "level_2_concept": "futex 阻塞通常意味着多个线程在竞争同一组互斥锁时出现了循环等待（死锁）或忘记解锁。",
            "level_3_direction": "检查所有 pthread_mutex_lock 的加锁顺序是否全局一致，确认每条分支路径在返回前都调用了 unlock。",
            "encouragement": "通过 strace 已经精准定位到阻塞点，理清锁顺序很快就能解决！",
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


async def generate_ai_feedback(
    problem: OSProblem,
    source_code: str,
    passed: bool,
    status: str,
    compile_output: str,
    actual_stdout: str,
    trace_summary: TraceSummary,
    grading_checks: list[GradingCheck],
) -> dict:
    behavior_failed = any(check.id != "stdout" and check.outcome == "failed" for check in grading_checks)
    if not settings.llm_api_key or status in {"SANDBOX_ERROR", "TRACE_ERROR"} or behavior_failed:
        return _rule_based_fallback(problem, passed, status, trace_summary, grading_checks)

    user_payload = {
        "problem_title": problem.title,
        "problem_category": problem.category,
        "problem_description": problem.description,
        "expected_stdout": problem.expected_stdout,
        "actual_stdout": actual_stdout[:1000],
        "status": status,
        "passed": passed,
        "compile_output": compile_output[:1000],
        "strace_summary": trace_summary.to_dict(),
        "grading_checks": [asdict(check) for check in grading_checks],
        "student_code": source_code[:3000],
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
        async with httpx.AsyncClient(timeout=20.0) as client:
            resp = await client.post(url, headers=headers, json=body)
            resp.raise_for_status()
            content = resp.json()["choices"][0]["message"]["content"]
            parsed = json.loads(content)
        fields = ("level_1_symptom", "level_2_concept", "level_3_direction", "encouragement")
        if not isinstance(parsed, dict) or any(
            not isinstance(parsed.get(field), str) or not parsed[field].strip() for field in fields
        ):
            raise ValueError("Invalid feedback response")
            parsed["source"] = f"llm:{settings.llm_model}"
            return parsed
    except Exception:
        return _rule_based_fallback(problem, passed, status, trace_summary, grading_checks)
