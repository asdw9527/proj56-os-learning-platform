from __future__ import annotations

import re
from typing import TYPE_CHECKING, TypedDict

if TYPE_CHECKING:
    from .sandbox_runner import SandboxResult
    from .strace_parser import TraceSummary


class Diagnostic(TypedDict, total=False):
    category: str
    tool: str
    code: str
    line: int
    column: int


COMPILE_CODES = {
    "COMPILE_ERROR": "编译或链接错误",
    "COMPILE_MISSING_HEADER": "缺少头文件",
    "COMPILE_UNDECLARED_IDENTIFIER": "标识符未声明",
    "COMPILE_SYNTAX_ERROR": "语法错误",
    "COMPILE_TYPE_ERROR": "类型或参数不匹配",
    "COMPILE_LINK_ERROR": "链接错误",
}
MEMORY_CODES = {
    "ASAN_HEAP_BUFFER_OVERFLOW": ("asan", "堆缓冲区越界"),
    "ASAN_STACK_BUFFER_OVERFLOW": ("asan", "栈缓冲区越界"),
    "ASAN_GLOBAL_BUFFER_OVERFLOW": ("asan", "全局缓冲区越界"),
    "ASAN_USE_AFTER_FREE": ("asan", "释放后访问"),
    "ASAN_INVALID_FREE": ("asan", "无效或重复释放"),
    "ASAN_MEMORY_ERROR": ("asan", "内存访问错误"),
    "UBSAN_ARRAY_BOUNDS": ("ubsan", "数组下标越界"),
    "UBSAN_NULL_POINTER": ("ubsan", "空指针相关的未定义行为"),
    "UBSAN_INTEGER_OVERFLOW": ("ubsan", "整型溢出"),
    "UBSAN_ALIGNMENT": ("ubsan", "地址未按类型要求对齐"),
    "UBSAN_UNDEFINED_BEHAVIOR": ("ubsan", "未定义行为"),
    "LSAN_MEMORY_LEAK": ("lsan", "检测到未释放的内存"),
}
_MAIN_LOCATION = re.compile(
    r"(?<![\w./\\])(?:/work/)?main\.c:(?P<line>[1-9]\d{0,6})(?::(?P<column>[1-9]\d{0,5}))?(?=[:\s]|$)"
)
_COMPILE_ERROR = re.compile(r"(?:^|:\s)(?:fatal )?error:\s*(?P<message>.+)$", re.I)
_ASAN = re.compile(r"^(?:==\d+==\s*)?ERROR: AddressSanitizer:\s*(?P<message>.+)", re.M)
_UBSAN = re.compile(r"^(?:/work/)?main\.c:\d+(?::\d+)?:\s+runtime error:\s*(?P<message>.+)", re.M)
_LSAN = re.compile(r"^(?:==\d+==\s*)?ERROR: LeakSanitizer: detected memory leaks\b", re.M)


def sanitize_diagnostic(diagnostic: Diagnostic | None) -> Diagnostic:
    """Keep only platform-defined classifications and location numbers."""
    if not diagnostic:
        return {}
    code = diagnostic.get("code")
    if not isinstance(code, str):
        return {}
    if code in COMPILE_CODES:
        safe: Diagnostic = {"category": "compile", "tool": "gcc", "code": code}
    elif code in MEMORY_CODES:
        safe = {"category": "memory", "tool": MEMORY_CODES[code][0], "code": code}
    elif code in {"HELGRIND_DATA_RACE", "HELGRIND_LOCK_ERROR"}:
        safe = {"category": "thread", "tool": "helgrind", "code": code}
    else:
        return {}
    for coordinate, limit in (("line", 9_999_999), ("column", 999_999)):
        value = diagnostic.get(coordinate)
        if type(value) is int and 0 < value <= limit:
            safe[coordinate] = value
    return safe


def _with_location(code: str, text: str) -> Diagnostic:
    diagnostic: Diagnostic = {"code": code}
    location = _MAIN_LOCATION.search(text)
    if location:
        diagnostic["line"] = int(location["line"])
        if location["column"]:
            diagnostic["column"] = int(location["column"])
    return sanitize_diagnostic(diagnostic)


def _compile_diagnostic(output: str) -> Diagnostic:
    for line in output.splitlines():
        match = _COMPILE_ERROR.search(line)
        if not match:
            continue
        message = match["message"].lower()
        if "undefined reference" in message:
            return _with_location("COMPILE_LINK_ERROR", line)
        if _MAIN_LOCATION.search(line):
            if "no such file or directory" in message:
                code = "COMPILE_MISSING_HEADER"
            elif "undeclared" in message or "implicit declaration" in message:
                code = "COMPILE_UNDECLARED_IDENTIFIER"
            elif any(term in message for term in (
                "incompatible", "conflicting types", "wrong type", "too many arguments",
                "too few arguments", "invalid operands", "unknown type name",
            )):
                code = "COMPILE_TYPE_ERROR"
            elif any(term in message for term in (
                "expected ", "missing terminating", "unterminated", "stray ",
            )):
                code = "COMPILE_SYNTAX_ERROR"
            else:
                code = "COMPILE_ERROR"
            return _with_location(code, line)
    if "undefined reference to" in output or "ld returned 1 exit status" in output:
        return _with_location("COMPILE_LINK_ERROR", "")
    return _with_location("COMPILE_ERROR", "")


def _memory_diagnostic(output: str) -> Diagnostic:
    if match := _ASAN.search(output):
        message = match["message"]
        for marker, code in (
            ("heap-buffer-overflow", "ASAN_HEAP_BUFFER_OVERFLOW"),
            ("stack-buffer-overflow", "ASAN_STACK_BUFFER_OVERFLOW"),
            ("global-buffer-overflow", "ASAN_GLOBAL_BUFFER_OVERFLOW"),
            ("heap-use-after-free", "ASAN_USE_AFTER_FREE"),
            ("double-free", "ASAN_INVALID_FREE"),
            ("bad-free", "ASAN_INVALID_FREE"),
            ("attempting free on address", "ASAN_INVALID_FREE"),
        ):
            if marker in message:
                return _with_location(code, output[match.start():])
        return _with_location("ASAN_MEMORY_ERROR", output[match.start():])
    if match := _UBSAN.search(output):
        message = match["message"]
        for marker, code in (
            ("out of bounds", "UBSAN_ARRAY_BOUNDS"),
            ("null pointer", "UBSAN_NULL_POINTER"),
            ("integer overflow", "UBSAN_INTEGER_OVERFLOW"),
            ("misaligned address", "UBSAN_ALIGNMENT"),
        ):
            if marker in message:
                return _with_location(code, match[0])
        return _with_location("UBSAN_UNDEFINED_BEHAVIOR", match[0])
    if match := _LSAN.search(output):
        return _with_location("LSAN_MEMORY_LEAK", output[match.start():])
    return {}


def enrich_trace(trace: TraceSummary, result: SandboxResult, problem_id: str) -> Diagnostic:
    """Extract one sanitized primary finding, preserving the existing trace evidence."""
    if result.status == "COMPILE_ERROR":
        diagnostic = _compile_diagnostic(result.compile_output)
    elif problem_id == "mem_safe_alloc" and result.status == "RUNTIME_ERROR":
        diagnostic = _memory_diagnostic(result.stderr)
    elif problem_id == "thread_mutex_sync" and result.race_check == "race":
        # Ignore the thread creation stacks before the conflicting access.
        report = result.stderr.partition("Possible data race")[2].partition("This conflicts")[0]
        diagnostic = _with_location("HELGRIND_DATA_RACE", report.replace(")", " "))
    elif problem_id == "thread_mutex_sync" and result.race_check == "lock_error":
        # Thread announcements can reference a creation site unrelated to the bad lock.
        finding = re.search(r"Thread #\d+:? (?!was created|is the program)", result.stderr)
        report = result.stderr[finding.start():] if finding else ""
        report = re.split(r"--------|Lock at .* was first observed", report, maxsplit=1)[0]
        diagnostic = _with_location("HELGRIND_LOCK_ERROR", report.replace(")", " "))
    else:
        diagnostic = {}
    code = diagnostic.get("code")
    if code in MEMORY_CODES:
        trace.diagnostic_tags = [tag for tag in trace.diagnostic_tags if tag != "NON_ZERO_EXIT"]
    if code and code not in trace.diagnostic_tags:
        trace.diagnostic_tags.append(code)
    return diagnostic
