"""Build and verify Proj56 in a disposable localhost Docker Compose project."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import secrets
import shutil
from statistics import median
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Barrier
from time import monotonic, sleep
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import ProxyHandler, Request, build_opener

ROOT = Path(__file__).resolve().parents[1]
PROCESS = "proc_fork_wait"
FIXTURES = ROOT / "tests" / "fixtures"
EXAMPLES = ROOT / "backend" / "app" / "examples"
TIMEOUT_SECONDS = 2
WORKERS = 4
BENCHMARK_REQUESTS = 8
HOST = "127.0.0.1"


def check(condition, message):
    if not condition:
        raise RuntimeError(message)


def compose(project, env, *args, capture=False, check_status=True):
    files = ["-f", str(ROOT / "docker-compose.yml")]
    if "PROJ56_SMOKE_COMPOSE_OVERRIDE" in env:
        files += ["-f", env["PROJ56_SMOKE_COMPOSE_OVERRIDE"]]
    return subprocess.run(
        ["docker", "compose", "-p", project, *files, *args],
        cwd=ROOT,
        env=env,
        check=check_status,
        text=True,
        capture_output=capture,
    )


def request(base_url, path, *, payload=None, token=None, expected_status=200, timeout=45):
    headers = {"Accept": "application/json"}
    if payload is not None:
        headers["Content-Type"] = "application/json"
    if token is not None:
        headers["X-Teacher-Token"] = token
    body = None if payload is None else json.dumps(payload).encode("utf-8")
    req = Request(base_url + path, data=body, headers=headers)
    direct = build_opener(ProxyHandler({}))
    try:
        with direct.open(req, timeout=timeout) as response:
            status, raw = response.status, response.read()
    except HTTPError as error:
        with error:
            status, raw = error.code, error.read()
    details = raw[:500].decode("utf-8", errors="replace")
    check(status == expected_status, f"{path} HTTP {status}，预期 {expected_status} · {details}")
    try:
        return json.loads(raw)
    except ValueError as error:
        raise RuntimeError(f"{path} 未返回 JSON · {details}") from error


def wait_ready(base_url):
    deadline = monotonic() + 45
    while monotonic() < deadline:
        try:
            if request(base_url, "/ready", timeout=5).get("status") == "ok":
                return
        except (OSError, URLError, RuntimeError):
            sleep(0.25)
    raise RuntimeError("本地评测服务未在 45 秒内就绪。")


def submit(base_url, problem_id, source, student):
    return request(base_url, "/api/submissions", payload={
        "student_id": student,
        "problem_id": problem_id,
        "source_code": source,
    })


def reference_source(lab):
    fixture = FIXTURES / (lab.id + ".c")
    if fixture.is_file():
        return fixture.read_text(encoding="utf-8")
    check(bool(lab.reference_code), f"{lab.id} 缺少参考实现。")
    return lab.reference_code


def fixture_variant(path, original, replacement):
    source = path.read_text(encoding="utf-8")
    check(source.count(original) == 1, f"验收变体找不到唯一替换位置 · {path.name}")
    return source.replace(original, replacement)


def verify_model_feedback(result, feedback, expected_model):
    source = feedback["source"]
    expected_source = f"llm:{expected_model}" if expected_model else "rule_fallback"
    check(source == expected_source, f"反馈来源为 {source}，预期 {expected_source}。")
    timeline_ids = {event["id"] for event in result["trace_summary"]["timeline"]}
    for level in ("level_2_concept", "level_3_direction"):
        ids = feedback.get("evidence_ids", {}).get(level, [])
        check(ids and timeline_ids.issuperset(ids), f"{level} 没有引用本次用例的证据。")


def verify_stream(base_url, source, expected_model):
    path = "/api/submissions/stream"
    body = json.dumps({
        "student_id": "smoke-stream",
        "problem_id": PROCESS,
        "source_code": source,
    }).encode("utf-8")
    req = Request(base_url + path, data=body, headers={
        "Accept": "application/x-ndjson",
        "Content-Type": "application/json",
    })
    direct = build_opener(ProxyHandler({}))
    with direct.open(req, timeout=45) as response:
        check(response.headers.get_content_type() == "application/x-ndjson", "提交流未返回 NDJSON。")
        try:
            events = [json.loads(line) for line in response if line.strip()]
        except ValueError as error:
            raise RuntimeError("提交流包含无效 JSON。") from error
    names = [event.get("type") for event in events]
    check(names.count("result") == 1 and "error" not in names, f"提交流结果异常 · {names}")
    result_index = names.index("result")
    stages = [event["stage"] for event in events[:result_index] if event["type"] == "progress"]
    check("compiling" in stages and "running" in stages and stages.index("compiling") < stages.index("running"),
          f"提交流缺少判分前的编译或运行进度 · {stages}")
    event = events[result_index]
    result = event["data"]
    check(result["status"] == "FAILED", "提交流应保留进程漏回收的判分。")
    check(result["ai_feedback"]["source"] == "rule_fallback", "判分应先带规则提示返回。")
    feedback = next((e["ai_feedback"] for e in events[result_index + 1:] if e["type"] == "feedback"), None)
    if expected_model:
        check(event["feedback_pending"] and feedback, "模型反馈应在判分后单独到达。")
        verify_model_feedback(result, feedback, expected_model)
    else:
        check(not event["feedback_pending"], "未启用模型时判分不应等待模型反馈。")
        verify_model_feedback(result, result["ai_feedback"], None)
    print("流式提交按顺序返回运行进度、判分及可用的反馈。", flush=True)


def check_outcome(result, check_id, expected):
    by_id = {item["id"]: item["outcome"] for item in result["trace_summary"]["grading_checks"]}
    check(by_id.get(check_id) == expected, f"{result['problem_id']} · {check_id} · {by_id}")


def verify_negative_labs(base_url):
    thread_source = r"""#include <stdio.h>
int main(void) {
    int count;
    if (scanf("%d", &count) != 1) return 1;
    printf("COUNT=%d\n", count * 2);
    return 0;
}
"""
    thread = submit(base_url, "thread_mutex_sync", thread_source, "smoke-negative-thread")
    check(thread["status"] == "FAILED", "只输出正确数字的程序应失去线程创建分。")
    check_outcome(thread, "stdout", "passed")
    check_outcome(thread, "worker_threads_started", "failed")

    race = submit(base_url, "thread_mutex_sync", (EXAMPLES / "thread_race.c").read_text(encoding="utf-8"),
                  "smoke-negative-race")
    check(race["status"] == "FAILED", "共享计数未同步时应观察到潜在竞争。")
    check_outcome(race, "worker_threads_started", "passed")
    check_outcome(race, "race_check", "failed")
    race_diag = race["trace_summary"]["diagnostic"]
    check(race_diag.get("code") == "HELGRIND_DATA_RACE" and race_diag.get("line"),
          f"未定位 Helgrind 报告的冲突访问 · {race_diag}")
    print("无锁计数反例被 Helgrind 识别，已定位到学生源码行。", flush=True)

    held_lock = fixture_variant(FIXTURES / "thread_mutex_sync.c", "return 0;",
                                "pthread_mutex_lock(&counter_lock); return 0;")
    locked = submit(base_url, "thread_mutex_sync", held_lock, "smoke-negative-lock")
    check(locked["status"] == "FAILED" and
          locked["trace_summary"]["diagnostic"].get("code") == "HELGRIND_LOCK_ERROR" and
          "still holds" in locked["stderr"], "线程退出时持锁应保留 Helgrind 报告，归入锁使用错误。")
    check_outcome(locked, "race_check", "failed")

    bad_unlock = fixture_variant(FIXTURES / "thread_mutex_sync.c", "return 0;",
                                 "pthread_mutex_unlock(&counter_lock); return 0;")
    unlocked = submit(base_url, "thread_mutex_sync", bad_unlock, "smoke-negative-unlock")
    unlock_diag = unlocked["trace_summary"]["diagnostic"]
    check(unlocked["status"] == "FAILED" and unlock_diag.get("code") == "HELGRIND_LOCK_ERROR"
          and unlock_diag.get("line") and "unlocked" in unlocked["stderr"],
          f"解锁错误应定位到源码行并保留报告 · {unlock_diag}")
    print("持锁退出和错误解锁均判为锁操作异常。", flush=True)

    sum_only = '#include <stdio.h>\nint main(void) { int n; if (scanf("%d", &n) != 1) return 1; ' \
               'printf("SUM=%d\\n", n * (n + 1) / 2); return 0; }'
    memory = submit(base_url, "mem_safe_alloc", sum_only, "smoke-negative-heap")
    check(memory["status"] == "FAILED", "输出正确但缺少堆分配、释放引用应判失败。")
    check_outcome(memory, "stdout", "passed")
    check_outcome(memory, "heap_api", "failed")

    static_only = (
        '#include <stdio.h>\nstatic int values[10001];\n'
        'int main(void) { int n, sum = 0; if (scanf("%d", &n) != 1) return 1; '
        'for (int i = 0; i < n; ++i) { values[i] = i + 1; sum += values[i]; } '
        'printf("SUM=%d\\n", sum); return 0; }\n'
    )
    static_result = submit(base_url, "mem_safe_alloc", static_only, "smoke-negative-static")
    for incorrect in (memory, static_result):
        cases = incorrect["trace_summary"]["case_results"]
        check(len(cases) == 4 and all(c["status"] == "FAILED" for c in cases), "应在四个用例中识别缺少堆分配。")
        for case in cases:
            check_outcome(case | {"problem_id": "mem_safe_alloc"}, "stdout", "passed")
            check_outcome(case | {"problem_id": "mem_safe_alloc"}, "heap_api", "failed")
    print("公式与静态数组全部输出正确，堆分配检查均未通过。", flush=True)

    memory_sources = (
        ("UBSAN_INTEGER_OVERFLOW", EXAMPLES / "mem_overflow.c"),
        ("ASAN_HEAP_BUFFER_OVERFLOW", EXAMPLES / "mem_bounds_failure.c"),
        ("LSAN_MEMORY_LEAK", EXAMPLES / "mem_leak.c"),
    )
    for code, path in memory_sources:
        memory = submit(base_url, "mem_safe_alloc", path.read_text(encoding="utf-8"), "smoke-negative-memory")
        diagnostic = memory["trace_summary"].get("diagnostic") or {}
        if code == "ASAN_HEAP_BUFFER_OVERFLOW":
            check(diagnostic.get("line") == 18 and not memory["timed_out"],
                  f"越界反例需要定位第 18 行 · {diagnostic} · {memory['status']}")
        check(
            memory["status"] in {"FAILED", "RUNTIME_ERROR"} and diagnostic.get("code") == code,
            f"内存诊断预期 {code} · {memory['status']} · {diagnostic} · {memory.get('stderr', '')[:300]}",
        )

    file_source = fixture_variant(FIXTURES / "fs_fd_rw.c", "O_CREAT | O_TRUNC | O_RDWR", "O_CREAT | O_RDWR")
    file_result = submit(base_url, "fs_fd_rw", file_source, "smoke-negative-file")
    check(file_result["status"] == "FAILED", "缺少 O_TRUNC 应判失败。")
    for name in ("stdout", "file_opened", "file_round_trip", "file_closed"):
        check_outcome(file_result, name, "passed")
    check_outcome(file_result, "file_open_flags", "failed")

    pipe = submit(
        base_url, "ipc_pipe_comm", (EXAMPLES / "pipe_writer_open.c").read_text(encoding="utf-8"),
        "smoke-negative-pipe",
    )
    check(pipe["status"] == "TIMEOUT" and pipe["timed_out"], "持有写端应让管道 EOF 用例超时。")
    check("POSSIBLE_PIPE_OR_IO_BLOCKING" in pipe["trace_summary"]["diagnostic_tags"],
          f"未观察到管道阻塞 · {pipe['trace_summary']['diagnostic_tags']}")
    check("read" in pipe["ai_feedback"]["level_1_symptom"], "管道读阻塞应优先解释等待 EOF 的原因。")

    scheduler_source = fixture_variant(FIXTURES / "sched_round_robin.c", "slice = quantum;", "slice = 8;")
    scheduler = submit(base_url, "sched_round_robin", scheduler_source, "smoke-negative-scheduler")
    check(scheduler["status"] == "FAILED" and scheduler["exit_code"] == 0,
          "不按输入时间片运行的调度模拟应判失败。")
    check_outcome(scheduler, "stdout", "failed")

    shared = submit(
        base_url, "mmap_shared_memory", (EXAMPLES / "shared_private.c").read_text(encoding="utf-8"),
        "smoke-negative-shared",
    )
    check(shared["status"] == "FAILED" and shared["exit_code"] == 0, "匿名私有映射应判失败。")
    check_outcome(shared, "children_reaped", "passed")
    check_outcome(shared, "shared_mapping", "failed")
    mapping_ids = shared["ai_feedback"]["evidence_ids"].get("level_1_symptom", [])
    check(any(event["id"] in mapping_ids and event["syscall"] == "mmap" and "MAP_PRIVATE" in event["args"]
              for event in shared["trace_summary"]["timeline"]), "私有映射提示必须关联错误的 mmap 事件。")
    print("线程、内存、文件、管道、轮转和共享内存反例通过验收。", flush=True)


def verify_core(base_url, token, expected_model=None):
    sys.path.insert(0, str(ROOT / "backend"))
    from app.problems import PROBLEMS

    reference = reference_source(PROBLEMS[PROCESS])
    negative_source = (FIXTURES / "process_without_wait.c").read_text(encoding="utf-8")
    problems = request(base_url, "/api/problems")
    check(len(problems) == 8 and {item["id"] for item in problems} == set(PROBLEMS),
          "公开课程未返回完整的八道实验。")
    process = next(problem for problem in problems if problem["id"] == PROCESS)
    check("TODO" in process["starter_code"], "公开实验缺少教学骨架。")
    check("reference_code" not in process, "公开实验返回了参考实现。")

    passed = submit(base_url, PROCESS, reference, "smoke-positive")
    check(passed["status"] == "PASSED", f"标准进程实验没有通过 · {passed}")
    trace = passed["trace_summary"]
    lifecycle = trace["process_lifecycle"]
    check(
        lifecycle["child_pids"] and lifecycle["child_pids"] == lifecycle["reaped_child_pids"],
        "成功案例没有提供匹配的创建和回收 PID。",
    )
    check(trace.get("timeline"), "成功案例没有返回结构化运行轨迹。")
    order = next(check for check in trace["grading_checks"] if check["id"] == "process_output_order")
    check(order["outcome"] == "passed" and len(order["evidence_ids"]) >= 3,
          "成功案例没有提供子进程写入、回收和父进程写入的证据。")

    failed = submit(base_url, PROCESS, negative_source, "smoke-negative")
    check(failed["status"] == "FAILED", f"未回收子进程应判定失败 · {failed}")
    checks = {
        check_data["id"]: check_data["outcome"]
        for check_data in failed["trace_summary"]["grading_checks"]
    }
    check(
        checks.get("stdout") == "passed"
        and checks.get("child_created") == "passed"
        and checks.get("children_reaped") == "failed"
        and checks.get("process_output_order") == "failed",
        f"未回收子进程的检查结果不完整 · {checks}",
    )
    verify_model_feedback(failed, failed["ai_feedback"], expected_model)
    if expected_model:
        print(f"真实模型 {expected_model} 返回了引用本次轨迹的分层提示。", flush=True)
    print("进程正反例通过验收。真实轨迹区分了相同输出下的回收行为。", flush=True)

    isolation_check = submit(
        base_url,
        PROCESS,
        """#include <errno.h>
#include <unistd.h>

int main(void) {
    if (geteuid() != 1000 || getegid() != 1000) return 1;
    if (access("/mnt/trace.log", W_OK) != -1 || errno != EACCES) return 2;
    return 0;
}
""",
        "smoke-isolation",
    )
    check(
        isolation_check["exit_code"] == 0 and isolation_check["trace_summary"]["timeline"],
        "学生程序应以 runner 身份执行，且无法写入 strace 证据文件。",
    )
    print("学生程序的运行身份和轨迹存储权限通过验收。", flush=True)

    request(base_url, "/api/teacher/stats", expected_status=403)
    filters = urlencode({
        "problem_id": PROCESS,
        "student_id": "smoke-negative",
        "status": "FAILED",
        "issue": "CHILDREN_REAPED_FAILED",
    })
    records = request(base_url, "/api/teacher/submissions?" + filters, token=token)
    check(records["total"] == 1, f"教师筛选应返回一条记录 · {records}")
    identifier = records["items"][0]["submission_id"]
    check(identifier == failed["submission_id"], "教师筛选返回了其他提交。")
    request(base_url, f"/api/teacher/submissions/{identifier}", expected_status=403)
    request(base_url, f"/api/submissions/{identifier}", token=token, expected_status=404)
    request(base_url, "/api/stats/errors", token=token, expected_status=404)
    detail = request(base_url, f"/api/teacher/submissions/{identifier}", token=token)
    check(
        detail["trace_summary"].get("timeline")
        and detail["ai_feedback"] == failed["ai_feedback"]
        and detail.get("source_code") == negative_source,
        "教师详情应返回实际提交的原始源码、轨迹及提示。",
    )
    stats = request(base_url, "/api/teacher/stats", token=token)
    lab = next(lab for lab in stats["labs"] if lab["problem_id"] == PROCESS)
    check(lab["total"] == 3 and lab["passed"] == 1, f"独立数据库的教师统计不符 · {lab}")
    print("教师口令、联合筛选、历史轨迹和通过率通过验收。", flush=True)
    verify_stream(base_url, negative_source, expected_model)

    for lab in PROBLEMS.values():
        if lab.id == PROCESS:
            continue
        result = submit(base_url, lab.id, reference_source(lab), "smoke-cases")
        cases = result["trace_summary"]["case_results"]
        check(
            result["status"] == "PASSED"
            and len(cases) == len(lab.cases)
            and all(case["status"] == "PASSED" for case in cases),
            f"{lab.id} 的分用例评测没有通过 · "
            f"{[(case['id'], case['status'], case['stderr'][:500]) for case in cases]}",
        )
        print(f"{lab.id} 通过 {len(cases)} 个真实容器用例。", flush=True)
        if lab.id == "thread_mutex_sync":
            single = next(case for case in cases if case["id"] == "single")
            check_outcome(single | {"problem_id": lab.id}, "race_check", "passed")
        if lab.id == "mem_safe_alloc":
            check_outcome(result, "heap_api", "passed")

    started = monotonic()
    timed_out = submit(
        base_url,
        PROCESS,
        "#include <unistd.h>\nint main(void) { sleep(12); return 0; }\n",
        "smoke-timeout",
    )
    elapsed = monotonic() - started
    check(timed_out["status"] == "TIMEOUT" and timed_out["timed_out"], "睡眠程序未被判定超时。")
    print(f"运行超时判定通过。配置 {TIMEOUT_SECONDS} 秒，请求耗时 {elapsed:.2f} 秒。", flush=True)
    early_exit = submit(base_url, PROCESS, "int main(void) { return 124; }\n", "smoke-exit-124")
    check(early_exit["status"] == "RUNTIME_ERROR" and early_exit["exit_code"] == 124 and not early_exit["timed_out"],
          f"程序主动退出 124 应归为普通运行错误 · {early_exit['status']}")

    deadlock = submit(
        base_url,
        "thread_lock_order",
        (EXAMPLES / "deadlock_opposite_lock_order.c").read_text(encoding="utf-8"),
        "smoke-deadlock",
    )
    trace = deadlock["trace_summary"]
    evidence = deadlock["ai_feedback"].get("evidence_ids", {})
    event_ids = {event["id"] for event in trace.get("timeline", []) if event["syscall"] == "futex"}
    check(
        deadlock["status"] == "TIMEOUT"
        and "FUTEX_WAIT_TIMEOUT" in trace["diagnostic_tags"]
        and any(event_ids.intersection(ids) for ids in evidence.values()),
        "双锁阻塞应被判定超时，且教学提示应能指向 futex 等待轨迹。"
        f" 本次状态 {deadlock['status']}，诊断 {trace['diagnostic_tags']}，证据 {evidence}。",
    )
    print("确定性双锁阻塞被判定为超时，反馈与 futex 等待事件已关联。", flush=True)
    verify_negative_labs(base_url)
    return [(lab_id, reference_source(PROBLEMS[lab_id]))
            for lab_id in (PROCESS, "fs_fd_rw", "mem_safe_alloc", "sched_round_robin")]


def benchmark(base_url, workloads):
    start_gate = Barrier(BENCHMARK_REQUESTS + 1, timeout=10)

    def run(index):
        start_gate.wait()
        started = monotonic()
        lab_id, source = workloads[index % len(workloads)]
        response = submit(base_url, lab_id, source, f"smoke-parallel-{index}")
        return response, monotonic() - started

    with ThreadPoolExecutor(max_workers=BENCHMARK_REQUESTS) as pool:
        futures = [pool.submit(run, index) for index in range(BENCHMARK_REQUESTS)]
        started = monotonic()
        start_gate.wait()
        responses, durations = zip(*(future.result() for future in futures))
    elapsed = monotonic() - started
    passed = sum(response["status"] == "PASSED" for response in responses)
    identifiers = {response["submission_id"] for response in responses}
    print(
        f"{BENCHMARK_REQUESTS} 个并发请求，混合 {len(workloads)} 类实验，沙箱并发上限 {WORKERS}。"
        f"通过 {passed}/{BENCHMARK_REQUESTS}，总耗时 {elapsed:.2f} 秒，"
        f"单请求中位数 {median(durations):.2f} 秒，最大值 {max(durations):.2f} 秒。",
        flush=True,
    )
    check(passed == BENCHMARK_REQUESTS, "并发正例存在未通过的请求。")
    check(len(identifiers) == BENCHMARK_REQUESTS, "并发提交记录不是独立编号。")


def main():
    parser = argparse.ArgumentParser(description="构建一次性 Compose 环境并验证评测和教师接口。")
    parser.add_argument("--no-cache", action="store_true", help="从 Dockerfile 重新构建全部镜像层")
    parser.add_argument("--reuse-sandbox-image", metavar="IMAGE", help="复用指定的本地沙箱镜像，只构建后端")
    parser.add_argument("--reuse-backend-image", metavar="IMAGE", help="复用本地后端依赖，并挂载当前源码")
    parser.add_argument("--require-model", action="store_true", help="用环境变量中的模型配置验证真实反馈")
    args = parser.parse_args()
    if shutil.which("docker") is None:
        parser.error("找不到 Docker。请在已启用 Docker Compose 的环境中运行。")
    if args.no_cache and (args.reuse_sandbox_image or args.reuse_backend_image):
        parser.error("--no-cache 和复用镜像选项请择一使用。")
    model_settings = ("LLM_BASE_URL", "LLM_API_KEY", "LLM_MODEL")
    if args.require_model and not all(os.environ.get(key) for key in model_settings):
        parser.error("--require-model 需要设置 LLM_BASE_URL、LLM_API_KEY 和 LLM_MODEL。")
    project = "proj56-smoke-" + secrets.token_hex(5)
    sandbox_image = f"{project}-os-sandbox:latest"
    token = secrets.token_urlsafe(24)
    db_password = secrets.token_hex(16)
    env = {
        **os.environ,
        "PLATFORM_PORT": "0",
        "SANDBOX_IMAGE": sandbox_image,
        "SANDBOX_TIMEOUT_SEC": str(TIMEOUT_SECONDS),
        "SANDBOX_MAX_CONCURRENCY": str(WORKERS),
        "SANDBOX_QUEUE_SIZE": str(BENCHMARK_REQUESTS + WORKERS),
        "POSTGRES_USER": "smoke",
        "POSTGRES_PASSWORD": db_password,
        "POSTGRES_DB": "proj56_smoke",
        "DATABASE_URL": f"postgresql+psycopg2://smoke:{db_password}@db:5432/proj56_smoke",
        "TEACHER_TOKEN": token,
        "LLM_BASE_URL": os.environ.get("LLM_BASE_URL", "https://api.deepseek.com/v1"),
        "LLM_MODEL": os.environ.get("LLM_MODEL", "deepseek-chat"),
        "LLM_API_KEY": os.environ["LLM_API_KEY"] if args.require_model else "",
        "LLM_TIMEOUT_SEC": os.environ.get("LLM_TIMEOUT_SEC", "20") if args.require_model else "2",
    }
    env.pop("PROJ56_SMOKE_COMPOSE_OVERRIDE", None)
    if args.reuse_backend_image:
        temp = TemporaryDirectory(prefix=project)
        override = Path(temp.name) / "mount-current-source.yml"
        override.write_text(
            "services:\n  backend:\n    volumes:\n      - ./backend/app:/app/app:ro\n",
            encoding="utf-8",
        )
        env["PROJ56_SMOKE_COMPOSE_OVERRIDE"] = str(override)
    else:
        temp = None
    backend_image = f"{project}-backend"
    try:
        build = ["build"]
        if args.no_cache:
            build.append("--no-cache")
        for service, existing, local in (
            ("sandbox-builder", args.reuse_sandbox_image, sandbox_image),
            ("backend", args.reuse_backend_image, backend_image),
        ):
            if existing:
                subprocess.run(["docker", "tag", existing, local], env=env, check=True)
            else:
                build.append(service)
        if build[-1] != "build":
            compose(project, env, *build)
        compose(project, env, "up", "--detach", "--no-build")
        host_port = compose(project, env, "port", "backend", "8000", capture=True).stdout.strip()
        check(host_port.startswith(HOST + ":"), f"测试端口必须绑定在本机 · {host_port}")
        base_url = "http://" + host_port
        wait_ready(base_url)
        print(f"独立 Compose 项目已就绪 · {project} · {base_url}", flush=True)
        workloads = verify_core(base_url, token, env["LLM_MODEL"] if args.require_model else None)
        benchmark(base_url, workloads)
    except (RuntimeError, OSError, subprocess.CalledProcessError) as error:
        print(f"验收失败 · {error}", file=sys.stderr, flush=True)
        compose(project, env, "logs", "--tail", "30", check_status=False)
        return 1
    finally:
        compose(project, env, "down", "--volumes", "--rmi", "local", check_status=False)
        subprocess.run(
            ["docker", "image", "rm", sandbox_image],
            env=env,
            capture_output=True,
            check=False,
        )
        if temp is not None:
            temp.cleanup()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
