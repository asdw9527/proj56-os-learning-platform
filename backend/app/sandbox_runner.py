from __future__ import annotations

from base64 import b64encode
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
import logging
import re
import socket
from dataclasses import dataclass
from uuid import uuid4

import docker
from docker.errors import DockerException, NotFound
from requests.exceptions import RequestException

from .config import settings
from .strace_parser import TRACE_GAP

logger = logging.getLogger(__name__)
WINDOW_BYTES = 120_000
MAX_BINARY_BASE64 = 3 * 1024 * 1024
SANDBOX_ERRORS = (DockerException, RequestException, OSError)


@dataclass
class SandboxResult:
    status: str  # OK / COMPILE_ERROR / TIMEOUT / RUNTIME_ERROR / SANDBOX_ERROR
    compile_output: str = ""
    stdout: str = ""
    stderr: str = ""
    exit_code: int = -1
    timed_out: bool = False
    raw_strace: str = ""
    trace_truncated: bool = False
    race_check: str = ""
    heap_api_evidence: bool | None = None


@dataclass
class _ExecOutput:
    exit_code: int
    stdout: str
    stderr: str
    stdout_truncated: bool


def _exec_bounded(
    container, command: list[str], stdout_limit: int, stderr_limit: int, *, user: str = ""
) -> _ExecOutput:
    api = container.client.api
    exec_id = api.exec_create(container.id, command, user=user)["Id"]
    stdout = bytearray()
    stderr = bytearray()
    stdout_truncated = False
    with closing(api.exec_start(exec_id, stream=True, demux=True)) as stream:
        for out_chunk, err_chunk in stream:
            if out_chunk:
                available = stdout_limit - len(stdout)
                stdout.extend(out_chunk[:available])
                stdout_truncated |= len(out_chunk) > available
            if err_chunk:
                stderr.extend(err_chunk[:stderr_limit - len(stderr)])
    exit_code = api.exec_inspect(exec_id)["ExitCode"]
    if exit_code is None:
        raise DockerException("沙箱命令未返回退出状态")
    return _ExecOutput(
        exit_code,
        stdout.decode("utf-8", errors="replace").replace("\x00", "�"),
        stderr.decode("utf-8", errors="replace").replace("\x00", "�"),
        stdout_truncated,
    )


def _write_file(container, path: str, contents: str) -> None:
    encoded = b64encode(contents.encode("utf-8")).decode("ascii")
    chunk_size = 16_384
    arguments = [
        encoded[index:index + chunk_size]
        for index in range(0, len(encoded), chunk_size)
    ]
    result = _exec_bounded(
        container,
        ["bash", "-c", 'printf "%s" "$@" | base64 -d > "$0"', path, *arguments],
        stdout_limit=0,
        stderr_limit=1_000,
    )
    if result.exit_code != 0:
        raise DockerException(f"无法写入沙箱工作区：{result.stderr.strip()}")


def _restore_program(container, encoded: str) -> None:
    # Each docker exec argument must stay below Linux's per-argument limit.
    for offset in range(0, len(encoded), 96_000):
        result = _exec_bounded(
            container,
            ["bash", "-c", 'printf "%s" "$1" | base64 -d >> app && chmod 700 app',
             "restore", encoded[offset:offset + 96_000]],
            stdout_limit=0, stderr_limit=500,
        )
        if result.exit_code:
            raise DockerException("无法恢复编译产物")


def _compile(container, source: str, memory: bool) -> SandboxResult:
    _write_file(container, "/work/main.c", source)
    flags = []
    if memory:
        flags = ["-fsanitize=address,undefined", "-fno-sanitize-recover=all", "-fno-pie", "-no-pie"]
    output = _exec_bounded(
        container,
        ["timeout", "-k", "1s", "12s", "gcc", "-O0", "-g", "-Wall", *flags,
         "/work/main.c", "-pthread", "-o", "/work/app"],
        stdout_limit=4_000, stderr_limit=4_000,
    )
    log = (output.stdout + output.stderr)[:4_000]
    if output.exit_code in (124, 137):
        log += "\n编译超过时间限制。"
    result = SandboxResult("COMPILE_ERROR" if output.exit_code else "OK",
                           compile_output=log, exit_code=output.exit_code)
    if memory and result.status == "OK":
        imports = _exec_bounded(container, ["nm", "-u", "/work/app"], 120_000, 1_000)
        if imports.exit_code == 0 and not imports.stdout_truncated:
            result.heap_api_evidence = _references_heap_api(imports.stdout)
        else:
            logger.warning("无法读取堆分配符号：%s", imports.stderr[:500])
    return result


def _references_heap_api(output: str) -> bool:
    imports = set()
    for line in output.splitlines():
        fields = line.split()
        if len(fields) == 2 and fields[0] in {"U", "w"}:
            symbol = fields[1].split("@", 1)[0].removeprefix("__interceptor_")
            imports.add(symbol)
    allocators = {"malloc", "calloc", "realloc", "aligned_alloc", "posix_memalign", "reallocarray"}
    return "free" in imports and not imports.isdisjoint(allocators)


# The reader lives outside timeout's process group. Its open pipe drains even
# when timeout terminates strace. The extra byte distinguishes a full window
# from an omitted middle. Descriptor 3 keeps student stderr out of the timer log.
_TRACE_COMMAND = r"""
set -e
mkfifo /mnt/events
exec 4<>/mnt/events
{ head -c "$2"; tail -c "$(($2 + 1))"; } </mnt/events >/mnt/trace.log 4>&- &
reader=$!
result=0
timeout -v -k 1s "$1" bash -c '
    export ASAN_OPTIONS=detect_leaks=0:symbolize=0
    exec strace -f -s 160 -tt -T \
        -e trace=process,file,memory,ipc,desc,signal,futex,clock_nanosleep,nanosleep \
        -u runner -o /mnt/events /work/app 2>&3 3>&-
' </work/input.txt 3>&2 2>/mnt/timer 4>&- || result=$?
exec 4>&-
wait "$reader"
exit "$result"
"""


def _split_trace(raw: str) -> tuple[str, bool]:
    if len(raw) <= 2 * WINDOW_BYTES:
        return raw, False
    head = raw[:WINDOW_BYTES].rpartition("\n")[0]
    tail = raw[-WINDOW_BYTES:].partition("\n")[2]
    return f"{head}\n{TRACE_GAP}\n{tail}", True


def _locate_asan_frames(container, report: str) -> str:
    """Resolve only the instrumented non-PIE app, after the timed trace ends."""
    if "ERROR: AddressSanitizer:" not in report:
        return report
    app_frame = r"(?m)^[ \t]*#\d+ (0x[0-9a-fA-F]{1,16}) +\(/work/app\+0x[0-9a-fA-F]+\)"
    frames = list(re.finditer(app_frame, report))[:16]
    if not frames:
        return report
    locations = _exec_bounded(
        container, ["timeout", "-k", "1s", "2s", "addr2line", "-e", "/work/app",
                    *(frame[1] for frame in frames)], 4_096, 500,
    )
    lines = locations.stdout.splitlines()
    if locations.exit_code or locations.stdout_truncated or len(lines) != len(frames):
        return report
    for frame, line in reversed(list(zip(frames, lines))):
        match = re.match(r"/work/main\.c:[1-9]\d{0,6}(?=\s|$)", line)
        if match:
            report = report[:frame.end()] + " " + match[0] + report[frame.end():]
    return report[:4_000]


def _run_traced(container, stdin: str, timeout: int, compile_log: str) -> SandboxResult:
    _write_file(container, "/work/input.txt", stdin)
    run = _exec_bounded(
        container, ["bash", "-c", _TRACE_COMMAND, "trace", f"{timeout}s", str(WINDOW_BYTES)],
        stdout_limit=8_000, stderr_limit=4_000, user="0:0",
    )
    trace = _exec_bounded(
        container,
        ["bash", "-c", 'if test -s /mnt/timer; then echo timer; else echo exit; fi; cat /mnt/trace.log'],
        stdout_limit=2 * WINDOW_BYTES + 20, stderr_limit=500, user="0:0",
    )
    reason, _, raw = trace.stdout.partition("\n")
    truncated_log, truncated = _split_trace(raw)
    timed_out = reason == "timer" and run.exit_code in (124, 137)
    stderr = run.stderr
    if trace.exit_code or not raw:
        status = "SANDBOX_ERROR"
        stderr += "\n未能取得 strace 运行轨迹。"
    elif timed_out:
        status = "TIMEOUT"
    elif run.stdout_truncated or run.exit_code:
        status = "RUNTIME_ERROR"
    else:
        status = "OK"
    if run.stdout_truncated:
        stderr += "\n标准输出超过 8000 字节，已截断。"
    return SandboxResult(
        status=status, compile_output=compile_log, stdout=run.stdout, stderr=stderr,
        exit_code=run.exit_code, timed_out=timed_out, raw_strace=truncated_log, trace_truncated=truncated,
    )


# A replay UID can execute the binary owned by runner, but cannot modify /work.
# Normal memory-only cases leave an empty private directory and no child process.
_LEAK_COMMAND = r"""
set -e
dir=$(mktemp -d)
cd "$dir"
export HOME="$dir" TMPDIR="$dir" ASAN_OPTIONS=detect_leaks=1
result=0
printf '%s' "$2" | timeout -v -k 1s "$1" /work/app || result=$?
cd /
rmdir "$dir" 2>/dev/null || true
exit "$result"
"""

# No student process may remain while a second case is being prepared. Also
# check shared writable storage/IPC. Restarting the same container drops its
# tmpfs and PID/IPC namespaces when a program has left any of these behind.
_LEAK_CLEAN = r"""
shopt -s nullglob dotglob
for proc in /proc/[0-9]*; do
    [[ "$proc" == /proc/1 || "$proc" == /proc/$$ ]] || exit 1
done
files=(/tmp/* /dev/shm/* /dev/mqueue/*)
(( ${#files[@]} == 0 )) || exit 1
for table in /proc/sysvipc/{shm,sem,msg}; do
    if [[ -r "$table" ]]; then
        { read -r header && ! read -r entry; } < "$table" || exit 1
    fi
done
exit 0
"""


class SandboxRunner:
    """Share the Docker connection pool, never a student's writable filesystem."""

    def __init__(self) -> None:
        self.client = docker.from_env(timeout=65)
        self.labels = {"proj56.sandbox": "true", "proj56.scope": settings.sandbox_scope}
        self.owner = socket.gethostname()
        # Compose preserves hostname across 'restart'. A backend container's start time
        # also works if two runner objects are instantiated in the same live backend.
        try:
            self.boot_id = self.client.containers.get(self.owner).attrs["State"]["StartedAt"]
        except NotFound:
            self.owner = f"host:{self.owner}"
            self.boot_id = uuid4().hex

    def clean_orphans(self) -> None:
        labels = [f"{key}={value}" for key, value in self.labels.items()]
        for container in self.client.containers.list(all=True, filters={"label": labels}):
            try:
                if container.status in {"exited", "dead"}:
                    container.remove()
                    continue
                owner = container.labels.get("proj56.owner")
                if not owner or owner.startswith("host:"):
                    continue
                if owner == self.owner:
                    if container.labels.get("proj56.boot_id") != self.boot_id:
                        container.remove(force=True)
                else:
                    try:
                        backend = self.client.containers.get(owner)
                    except NotFound:
                        container.remove(force=True)
                    else:
                        if backend.status in {"exited", "dead"}:
                            container.remove(force=True)
            except DockerException:
                logger.warning("清理旧沙箱失败 %s", container.short_id, exc_info=True)

    @contextmanager
    def _container(self, *, trace: bool = True, lifetime: int = 60) -> Iterator:
        container = self.client.containers.create(
            image=settings.sandbox_image, command=["sleep", str(lifetime)],
            labels={**self.labels, "proj56.owner": self.owner, "proj56.boot_id": self.boot_id},
            network_disabled=True, read_only=True,
            tmpfs={
                "/work": "rw,exec,nosuid,nodev,size=32m,uid=1000,gid=1000,mode=0711",
                "/tmp": "rw,noexec,nosuid,nodev,size=8m,mode=1777",
                "/mnt": "rw,noexec,nosuid,nodev,size=4m,uid=0,gid=0,mode=0700",
            },
            mem_limit="128m", nano_cpus=500_000_000, pids_limit=64,
            cap_drop=["ALL"],
            cap_add=["SETUID", "SETGID", "SYS_PTRACE", "KILL"] if trace else [],
            security_opt=["no-new-privileges=true"], working_dir="/work", user="runner",
        )
        try:
            container.start()
            yield container
        finally:
            try:
                container.remove(force=True)
            except NotFound:
                pass
            except DockerException:
                logger.warning("沙箱清理失败 %s", container.short_id, exc_info=True)

    def _check_leaks(self, binary: str, cases: list[tuple[str, SandboxResult]], timeout: int) -> None:
        index = 0
        try:
            with self._container(trace=False, lifetime=60 + len(cases) * (timeout + 2)) as container:
                needs_binary = True
                for index, (stdin, result) in enumerate(cases):
                    if index and _exec_bounded(container, ["bash", "-c", _LEAK_CLEAN], 0, 500).exit_code:
                        container.restart(timeout=0)
                        needs_binary = True
                    if needs_binary:
                        _restore_program(container, binary)
                        ready = _exec_bounded(container, ["chmod", "0555", "/work/app"], 0, 500)
                        if ready.exit_code:
                            raise DockerException("无法准备泄漏复核程序")
                        needs_binary = False
                    uid = 1001 + index
                    replay = _exec_bounded(
                        container, ["bash", "-c", _LEAK_COMMAND, "leak-check", f"{timeout}s", stdin],
                        stdout_limit=0, stderr_limit=4_000, user=f"{uid}:{uid}",
                    )
                    if replay.exit_code:
                        result.stderr = (replay.stderr + "\n" + result.stderr).strip()[:4_000]
                        result.exit_code = replay.exit_code
                        result.timed_out = "timeout: sending signal" in replay.stderr and replay.exit_code in (124, 137)
                        result.status = "TIMEOUT" if result.timed_out else "RUNTIME_ERROR"
                        if "LeakSanitizer has encountered a fatal error" in replay.stderr:
                            result.status = "SANDBOX_ERROR"
        except SANDBOX_ERRORS:
            logger.exception("独立泄漏复核沙箱不可用")
            for _, result in cases[index:]:
                result.status = "SANDBOX_ERROR"
                result.stderr = (result.stderr + "\n独立泄漏复核沙箱不可用。").strip()

    def _check_races(self, binary: str, stdin: str, result: SandboxResult) -> None:
        """Run one small counter case under Helgrind without strace overhead."""
        with self._container(trace=False) as container:
            _restore_program(container, binary)
            _write_file(container, "/work/input.txt", stdin)
            replay = _exec_bounded(
                container,
                ["bash", "-c", "exec timeout -k 1s 10s valgrind --tool=helgrind --quiet "
                 "--error-exitcode=77 --history-level=approx /work/app < /work/input.txt"],
                stdout_limit=0, stderr_limit=4_000,
            )
        if replay.exit_code == 0:
            result.race_check = "clean"
        elif replay.exit_code == 77:
            result.race_check = "race" if "Possible data race" in replay.stderr else "lock_error"
        else:
            # Distinguish runtime/tool failure from a confirmed observation.
            result.race_check = "unavailable"
            logger.warning("Helgrind 复核未完成，退出码 %s", replay.exit_code)
        if replay.stderr:
            result.stderr = (replay.stderr + "\n" + result.stderr).strip()[:8_000]

    def run_cases(
        self, source: str, inputs: list[str], *, check_memory: bool = False,
        race_case: int | None = None, on_case: Callable[[int], None] | None = None,
        timeout: int | None = None,
    ) -> list[SandboxResult]:
        results = []
        limit = timeout or settings.sandbox_timeout_sec
        binary = ""
        try:
            for index, stdin in enumerate(inputs):
                with self._container() as container:
                    if index == 0:
                        compilation = _compile(container, source, check_memory)
                        if compilation.status != "OK":
                            return [compilation]
                        if len(inputs) > 1 or check_memory or race_case is not None:
                            artifact = _exec_bounded(container, ["base64", "-w0", "/work/app"],
                                                     MAX_BINARY_BASE64, 500)
                            if artifact.exit_code or artifact.stdout_truncated or not artifact.stdout:
                                return [SandboxResult("COMPILE_ERROR", compile_output="无法读取编译产物或大小超过 2.25 MiB。")]
                            binary = artifact.stdout
                    else:
                        _restore_program(container, binary)
                    if on_case:
                        on_case(index + 1)
                    result = _run_traced(container, stdin, limit, compilation.compile_output)
                    if check_memory and result.status == "RUNTIME_ERROR":
                        result.stderr = _locate_asan_frames(container, result.stderr)
                result.heap_api_evidence = compilation.heap_api_evidence
                if index == race_case and result.status == "OK":
                    self._check_races(binary, stdin, result)
                results.append(result)
                if result.status == "SANDBOX_ERROR":
                    break
        except SANDBOX_ERRORS:
            logger.exception("Docker 沙箱执行失败")
            results.append(SandboxResult("SANDBOX_ERROR", stderr="沙箱不可用，请联系教师检查服务。"))
        if check_memory:
            replay_cases = [(stdin, result) for stdin, result in zip(inputs, results) if result.status == "OK"]
            if replay_cases:
                self._check_leaks(binary, replay_cases, limit)
        return results
