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
            if request(base_url, "/health", timeout=2).get("status") == "ok":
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


def verify_core(base_url, token, expected_model=None):
    sys.path.insert(0, str(ROOT / "backend"))
    from app.problems import PROBLEMS

    reference = reference_source(PROBLEMS[PROCESS])
    negative_source = (FIXTURES / "process_without_wait.c").read_text(encoding="utf-8")
    problems = request(base_url, "/api/problems")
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
    if expected_model:
        feedback = failed["ai_feedback"]
        expected_source = f"llm:{expected_model}"
        check(feedback["source"] == expected_source, f"本次未收到合格的模型反馈 · {feedback['source']}")
        timeline_ids = {event["id"] for event in failed["trace_summary"]["timeline"]}
        for level in ("level_2_concept", "level_3_direction"):
            ids = feedback.get("evidence_ids", {}).get(level, [])
            check(ids and timeline_ids.issuperset(ids), f"{level} 没有引用本次用例的证据。")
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
    detail = request(base_url, f"/api/teacher/submissions/{identifier}", token=token)
    check(
        detail["trace_summary"].get("timeline")
        and detail["ai_feedback"] == failed["ai_feedback"]
        and "source_code" not in detail,
        "历史记录应保存轨迹和提示。详情中出现了缺失信息或参考之外的字段。",
    )
    stats = request(base_url, "/api/teacher/stats", token=token)
    lab = next(lab for lab in stats["labs"] if lab["problem_id"] == PROCESS)
    check(lab["total"] == 3 and lab["passed"] == 1, f"独立数据库的教师统计不符 · {lab}")
    print("教师口令、联合筛选、历史轨迹和通过率通过验收。", flush=True)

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

    deadlock = submit(
        base_url,
        "thread_lock_order",
        (FIXTURES / "deadlock_opposite_lock_order.c").read_text(encoding="utf-8"),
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
    return reference


def benchmark(base_url, source):
    start_gate = Barrier(BENCHMARK_REQUESTS + 1, timeout=10)

    def run(index):
        start_gate.wait()
        started = monotonic()
        response = submit(base_url, PROCESS, source, f"smoke-parallel-{index}")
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
        f"{BENCHMARK_REQUESTS} 个并发请求，沙箱并发上限 {WORKERS}。"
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
        reference = verify_core(base_url, token, env["LLM_MODEL"] if args.require_model else None)
        benchmark(base_url, reference)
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
