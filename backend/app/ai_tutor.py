from __future__ import annotations

import asyncio
import json
import re

import httpx

from .config import settings
from .diagnostics import COMPILE_CODES, MEMORY_CODES, Diagnostic, sanitize_diagnostic
from .grading import GradingCheck
from .problems import OSProblem
from .strace_parser import TraceSummary

SYSTEM_PROMPT = """你是一名操作系统课程助教。测试事实和规则已由平台提供。
保留规则中的事实边界。一次 futex 等待或超时只能当作线索，不得描述为已证实的死锁。
返回一个 JSON 对象，包含 level_2_concept（一段讲清相关原理的中文）、
level_3_direction（一段启发学生自己检查的中文）和 evidence_ids（以这两个层级为键的对象）。
严格按 reply_template 的格式输出。原样复制其中的 evidence_ids 对象和两个数组，包括空数组。
结合运行事实，提出能让学生自己验证预测的问题，每一层只写一两句话。不要照抄原理和方向。
可以用单个反引号标注系统调用名称、文件位置、事件编号、返回值、标志组合或术语，每处至多 32 个字符。
编译器、内存或线程检查器给出的类别和源码行号属于诊断信息。未给出具体源码行时，避免推测行号。
不要复述隐藏用例输出、给出实现代码、完整算法步骤或直接可提交的答案。
"""
MODEL_LEVELS = ("level_2_concept", "level_3_direction")
MODEL_MAX_EVIDENCE = 3
CODE_OUTPUT = re.compile(
    r"""[{}]|\x60|~~~|#\s*include|\b(?:int|void)\s+main\s*\(|"""
    r"""(?:^|\n)\s*(?:return|goto|break|continue)\b[^;\n]*;|"""
    r"""\b[a-zA-Z_]\w*\s*\([^()\n]*\)\s*;"""
)
INLINE_LABEL = re.compile(r"(?<!\x60)\x60([^\x60{};\r\n]{1,32})\x60(?!\x60)")
# A short code fragment can still give away the implementation. Allow API
# names with empty parentheses but not a call with concrete arguments.
INLINE_CODE = re.compile(
    r"[A-Za-z_][A-Za-z_0-9]*\s*\(\s*[^)\s]|\+\+|--|"
    r"^\s*(?:return|goto|break|continue)\b|(?<![=!<>])=(?!=)"
)
EVENT_ID = re.compile(r"[A-Za-z0-9_-]{1,48}")
EVENT_VALUE = re.compile(r"[A-Za-z0-9_:.+-]{1,64}")


def _diagnostic_feedback(diagnostic: Diagnostic) -> dict[str, str]:
    code = diagnostic["code"]
    location = f"（学生源码第 {diagnostic['line']} 行）" if "line" in diagnostic else ""
    source = {"gcc": "GCC", "asan": "AddressSanitizer", "ubsan": "UBSan", "lsan": "LeakSanitizer"}
    label = COMPILE_CODES[code] if code in COMPILE_CODES else MEMORY_CODES[code][1]
    concepts = {
        "COMPILE_MISSING_HEADER": ("编译器需要在头文件搜索路径中找到声明。", "核对诊断行中的头文件拼写和所用 API 的头文件。"),
        "COMPILE_UNDECLARED_IDENTIFIER": ("C 标识符使用前需要可见的声明。", "核对诊断行及其作用域内的拼写、声明和头文件。"),
        "COMPILE_SYNTAX_ERROR": ("编译器通常在无法继续解析时报告位置。", "从该行向前核对分号、括号和引号是否成对。"),
        "COMPILE_TYPE_ERROR": ("函数签名要求实参与形参的类型和数量匹配。", "对照声明检查调用位置的参数数量和类型。"),
        "COMPILE_LINK_ERROR": ("编译成功的目标文件仍需要在链接时解析符号。", "核对函数名、定义和依赖库是否参与链接。"),
        "ASAN_USE_AFTER_FREE": ("释放后指针仍可能保留旧地址，所指对象的生命周期已经结束。", "沿指针的传递路径核对最后一次读写和释放的先后顺序。"),
        "ASAN_INVALID_FREE": ("释放操作要求匹配尚未释放的动态分配对象。", "检查各条退出和清理路径是否重复释放或传入了非起始地址。"),
        "UBSAN_NULL_POINTER": ("通过空指针读取或写入属于未定义行为。", "检查指针初始化及内存分配失败时的控制流。"),
        "UBSAN_INTEGER_OVERFLOW": ("有符号整数超出可表示范围会触发未定义行为。", "估算表达式在边界输入时的最大和最小值，核对中间计算的类型。"),
        "UBSAN_ALIGNMENT": ("某些类型要求地址满足对齐约束。", "核对指针转换前后的地址以及对象的声明类型。"),
        "LSAN_MEMORY_LEAK": ("程序结束时仍有分配的内存未被释放。", "从报告指出的分配点出发，逐条检查正常返回和错误返回的释放路径。"),
    }
    if "BUFFER_OVERFLOW" in code or code == "UBSAN_ARRAY_BOUNDS":
        concept, direction = (
            "数组末尾的合法下标比元素个数小一，最后一次访问是否有效取决于实际分配长度。",
            "用空输入和单元素输入逐步检查下标初值、循环条件和最后一次访问。",
        )
    else:
        concept, direction = concepts.get(
            code, ("平台根据编译器或运行时检查器报告了这一类错误。", "阅读本次诊断，先检查最早出现错误的位置及其前后的数据流。")
        )
    return {
        "source": "rule_fallback",
        "level_1_symptom": f"{source[diagnostic['tool']]} 报告{label}{location}。",
        "level_2_concept": concept,
        "level_3_direction": direction,
    }


def rule_based_feedback(
    problem: OSProblem,
    passed: bool,
    status: str,
    trace_summary: TraceSummary,
    grading_checks: list[GradingCheck],
    *,
    diagnostic: Diagnostic | None = None,
) -> dict:
    if status in {"SANDBOX_ERROR", "TRACE_ERROR"}:
        return {
            "source": "rule_fallback",
            "level_1_symptom": "评测服务未取得完成本次判分所需的运行证据。",
            "level_2_concept": "行为检查需要足够完整的系统调用轨迹。",
            "level_3_direction": "请重试一次。如果仍然失败，请将提交编号和错误信息交给平台维护者。",
        }

    diagnostic = sanitize_diagnostic(diagnostic)
    if diagnostic and diagnostic["tool"] != "helgrind":
        return _diagnostic_feedback(diagnostic)

    lifecycle = trace_summary.process_lifecycle
    failed_checks = {check.id for check in grading_checks if check.outcome == "failed"}
    if "race_check" in failed_checks:
        location = f"（学生源码第 {diagnostic['line']} 行）" if "line" in diagnostic else ""
        if diagnostic.get("code") == "HELGRIND_LOCK_ERROR":
            return {
                "source": "rule_fallback",
                "level_1_symptom": f"Helgrind 在独立复核中报告锁使用异常{location}。",
                "level_2_concept": "互斥锁的状态与持有线程有关，线程退出时也需要妥善处理仍持有的锁。",
                "level_3_direction": "沿各线程的正常和提前退出路径核对加锁、解锁时的持有者和顺序。",
            }
        return {
            "source": "rule_fallback",
            "level_1_symptom": f"Helgrind 在独立复核中报告可能存在数据竞争{location}。",
            "level_2_concept": "即使某次计数恰好正确，两个线程缺少同步的冲突访问也可能丢失更新。",
            "level_3_direction": "对照报告中的两处访问，检查读、修改和写回是否由同一把锁保护。",
        }
    if "heap_api" in failed_checks:
        return {
            "source": "rule_fallback",
            "level_1_symptom": "在程序的符号检查中未同时找到堆分配和释放接口。",
            "level_2_concept": "动态数组需要按实际输入分配堆空间，最后一次使用后释放这块空间。",
            "level_3_direction": "从读入元素个数开始，检查数组的存储来自哪里，以及哪条路径负责释放它。",
        }
    if problem.id == "sched_round_robin" and "stdout" in failed_checks:
        return {
            "source": "rule_fallback",
            "level_1_symptom": "模拟的运行序列或任务完成时刻与本次用例不符。",
            "level_2_concept": "轮转调度的决策取决于剩余时间、到达时刻和就绪队列顺序。",
            "level_3_direction": "手算第一个时间片结束时队列中有哪些任务，核对新到达任务与重新入队任务的顺序。",
        }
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
    if "file_opened" in failed_checks:
        return {
            "source": "rule_fallback",
            "level_1_symptom": "没有观察到符合本题要求的文件打开操作。",
            "level_2_concept": "打开模式决定描述符的读写权限，以及是否创建文件或截断已有内容。",
            "level_3_direction": "先核对 open 或 openat 的路径、打开标志和返回值，再检查之后的读写。",
        }
    if "file_open_flags" in failed_checks:
        return {
            "source": "rule_fallback",
            "level_1_symptom": "文件已经打开，打开标志中缺少题目要求的截断语义。",
            "level_2_concept": "创建文件和清空已有内容是两种操作。用较短的内容覆盖旧文件时，末尾可能保留旧字节。",
            "level_3_direction": "查看打开文件事件的标志位，预测同一路径第二次写入短文本后文件的长度。",
        }
    if "shared_mapping" in failed_checks:
        return {
            "source": "rule_fallback",
            "level_1_symptom": "父进程没有建立题目要求的可读写匿名共享映射。",
            "level_2_concept": "fork 后父子进程各有独立的虚拟地址空间。子进程继承父进程已有的映射，写入能否相互可见取决于该映射的共享方式。",
            "level_3_direction": "只看父进程在 fork 之前的 mmap 事件。根据其中的映射标志，预测子进程写入后父进程能读到什么。",
        }
    if {"shared_unmapped", "shared_child_observation"} & failed_checks:
        return {
            "source": "rule_fallback",
            "level_1_symptom": "共享映射的释放或回收后输出检查未通过。",
            "level_2_concept": "父进程需要在映射仍有效时取得子进程写入的结果。等待调用可以确认子进程何时结束。",
            "level_3_direction": "按父进程 PID 核对等待返回、输出和解除映射的时机，比较映射地址和长度。",
        }
    if "file_round_trip" in failed_checks or "file_closed" in failed_checks:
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
    if "POSSIBLE_PIPE_OR_IO_BLOCKING" in tags and problem.id == "ipc_pipe_comm":
        pending = {event["syscall"] for event in trace_summary.events if event["kind"] == "blocked"}
        if "read" in pending:
            return {
                "source": "rule_fallback",
                "level_1_symptom": "程序超时，轨迹末尾的 read 仍在等待。",
                "level_2_concept": "管道暂时为空时，只要还有进程持有写端，阻塞式读取就可能继续等待。所有写端关闭且缓冲区读空后，读取才会返回 EOF。",
                "level_3_direction": "从 pipe 返回的两个描述符出发，按 PID 列出 fork 后各自持有的写端。最后一次读取时，还有谁可能写入？",
            }
    if "POSSIBLE_PIPE_OR_IO_BLOCKING" in tags:
        return {
            "source": "rule_fallback",
            "level_1_symptom": "运行超时，轨迹末尾存在尚未完成的读写调用。",
            "level_2_concept": "阻塞式读写需要等待数据或缓冲区空间。例如管道满时，写入端可能在等待另一端读取。",
            "level_3_direction": "从等待事件的描述符定位另一端，核对两个进程的读写和关闭顺序。",
        }
    if "PROCESS_WAIT_TIMEOUT" in tags:
        return {
            "source": "rule_fallback",
            "level_1_symptom": "运行超时，轨迹中有等待子进程结束的系统调用尚未完成。",
            "level_2_concept": "阻塞式等待需要等到满足条件的子进程状态变化。",
            "level_3_direction": "先确认父进程等待的 PID，再查看对应子进程是否仍在运行或等待 I/O。",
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


class _FeedbackRejected(ValueError):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _validate_model_feedback(
    parsed: object, candidates: dict[str, list[str]], expected_stdout: str
) -> tuple[dict[str, str], dict[str, list[str]]]:
    if not isinstance(parsed, dict) or not isinstance(parsed.get("evidence_ids"), dict):
        raise _FeedbackRejected("invalid_response")
    hints, links = {}, {}
    for level in MODEL_LEVELS:
        value = parsed.get(level)
        ids = parsed["evidence_ids"].get(level)
        permitted = candidates.get(level, [])
        if not isinstance(value, str) or not 8 <= len(value.strip()) <= 240:
            raise _FeedbackRejected("invalid_text")
        if "\x60\x60\x60" in value or any(
            not label.strip() or INLINE_CODE.search(label) for label in INLINE_LABEL.findall(value)
        ):
            raise _FeedbackRejected("invalid_text")
        plain_text = INLINE_LABEL.sub(r"\1", value)
        if CODE_OUTPUT.search(plain_text):
            raise _FeedbackRejected("invalid_text")
        if expected_stdout and any(
            line in plain_text or line in value for line in expected_stdout.splitlines() if len(line) >= 8
        ):
            raise _FeedbackRejected("answer_disclosure")
        if (not isinstance(ids, list) or len(ids) > MODEL_MAX_EVIDENCE
                or any(not isinstance(item, str) or item not in permitted for item in ids)
                or bool(ids) != bool(permitted)):
            raise _FeedbackRejected("invalid_evidence")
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
    diagnostic: Diagnostic | None = None,
) -> dict:
    if status in {"PASSED", "SANDBOX_ERROR", "TRACE_ERROR"}:
        return {**fallback, "ai_status": "skipped", "ai_fallback_reason": "not_requested"}
    if not settings.llm_api_key:
        return {**fallback, "ai_status": "fallback", "ai_fallback_reason": "missing_config"}

    candidates = {
        level: list(dict.fromkeys(
            event_id for event_id in fallback.get("evidence_ids", {}).get(level, [])
            if isinstance(event_id, str) and EVENT_ID.fullmatch(event_id)
        ))[:MODEL_MAX_EVIDENCE]
        for level in MODEL_LEVELS
    }
    candidate_ids = {event_id for ids in candidates.values() for event_id in ids}
    safe_checks = [
        {"id": check.id, "label": check.label, "outcome": check.outcome}
        for check in grading_checks
    ]

    user_payload = {
        "problem_title": problem.title,
        "problem_category": problem.category,
        "case": {"id": case_id, "title": case_title},
        "status": status,
        "grading_checks": safe_checks,
        "diagnostic": sanitize_diagnostic(diagnostic),
        "observed_symptom": fallback["level_1_symptom"],
        "rule_concept": fallback["level_2_concept"],
        "rule_direction": fallback["level_3_direction"],
        "evidence_ids_by_level": candidates,
        "reply_template": {
            "level_2_concept": "用中文解释对应原理",
            "level_3_direction": "引导学生自行排查的中文问题",
            "evidence_ids": candidates,
        },
        "observed_events": [
            {key: value for key in ("id", "timestamp", "pid", "syscall", "kind", "child_pid")
             if isinstance(value := event.get(key), str) and EVENT_VALUE.fullmatch(value)}
            for event in evidence_events if event.get("id") in candidate_ids
        ],
    }

    url = f"{settings.llm_base_url.rstrip('/')}/chat/completions"
    headers = {"Authorization": f"Bearer {settings.llm_api_key}", "Content-Type": "application/json"}
    body = {
        "model": settings.llm_model,
        "temperature": 0.1,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": json.dumps(user_payload, ensure_ascii=False)},
        ],
    }

    try:
        async with asyncio.timeout(settings.llm_timeout_sec):
            async with httpx.AsyncClient(timeout=httpx.Timeout(settings.llm_timeout_sec), trust_env=False) as client:
                resp = await client.post(url, headers=headers, json=body)
                resp.raise_for_status()
                content = resp.json()["choices"][0]["message"]["content"]
                parsed = json.loads(content)
        hints, links = _validate_model_feedback(parsed, candidates, expected_stdout)
        if problem.id == "mmap_shared_memory":
            # Reject known misconceptions observed during the MAP_PRIVATE review.
            for hint in hints.values():
                plain = re.sub(r"[\s\x60]", "", hint)
                same_space = re.search(
                    r"(?<!不)(?<!未)(?<!非)(?:共享|共用)(?:同一[个片]?|相同的?)?(?:虚拟)?地址空间", plain
                )
                child_flags = re.search(
                    r"子进程(?:应当?|需要?|是否|检查|确认){1,4}[^。？！]{0,10}设置[^。？！]{0,6}MAP_", plain
                )
                private_as_shared = re.search(
                    r"共享映射[，,]?(?:其)?(?:标志|模式)(?:位)?(?:为|是)MAP_PRIVATE", plain
                )
                if same_space or child_flags or private_as_shared:
                    raise _FeedbackRejected("mapping_concept")
    except (TimeoutError, httpx.TimeoutException):
        return {**fallback, "ai_status": "fallback", "ai_fallback_reason": "timeout"}
    except httpx.HTTPStatusError:
        return {**fallback, "ai_status": "fallback", "ai_fallback_reason": "provider_http_error"}
    except (httpx.RequestError, httpx.InvalidURL):
        return {**fallback, "ai_status": "fallback", "ai_fallback_reason": "provider_unavailable"}
    except _FeedbackRejected as exc:
        return {**fallback, "ai_status": "fallback", "ai_fallback_reason": exc.reason}
    except (KeyError, IndexError, TypeError, ValueError):
        return {**fallback, "ai_status": "fallback", "ai_fallback_reason": "invalid_response"}
    return {
        "source": f"llm:{settings.llm_model}",
        "ai_status": "accepted",
        "level_1_symptom": fallback["level_1_symptom"],
        **hints,
        "evidence_ids": {**fallback["evidence_ids"], **links},
    }
