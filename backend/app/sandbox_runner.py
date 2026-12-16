from __future__ import annotations

from base64 import b64encode
from contextlib import closing
from dataclasses import dataclass

import docker
from docker.errors import DockerException

from .config import settings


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
        stdout.decode("utf-8", errors="replace"),
        stderr.decode("utf-8", errors="replace"),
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


def run_in_sandbox(
    source_code: str, stdin_data: str = "", timeout_sec: int | None = None, *, check_memory: bool = False
) -> SandboxResult:
    timeout = timeout_sec or settings.sandbox_timeout_sec
    client = None
    container = None
    try:
        client = docker.from_env()
        container = client.containers.create(
            image=settings.sandbox_image,
            command=["sleep", "60"],
            network_disabled=True,
            read_only=True,
            tmpfs={
                "/work": "rw,exec,nosuid,nodev,size=32m,uid=1000,gid=1000,mode=0711",
                "/tmp": "rw,noexec,nosuid,nodev,size=8m,mode=1777",
                "/mnt": "rw,noexec,nosuid,nodev,size=4m,uid=0,gid=0,mode=0700",
            },
            mem_limit="128m",
            nano_cpus=500_000_000,  # 0.5 vCPU
            pids_limit=64,          # 防 Fork 炸弹
            cap_drop=["ALL"],
            cap_add=["SETUID", "SETGID", "SYS_PTRACE", "KILL"],
            security_opt=["no-new-privileges=true"],
            working_dir="/work",
            user="runner",
        )
        container.start()

        # 从容器内部写入 tmpfs，避免归档接口对只读根文件系统的限制。
        _write_file(container, "/work/main.c", source_code)
        _write_file(container, "/work/input.txt", stdin_data)

        # 1. 编译阶段
        instrumentation = [
            "-fsanitize=address,undefined", "-fno-sanitize-recover=all", "-fno-pie", "-no-pie"
        ] if check_memory else []
        comp_res = _exec_bounded(
            container,
            ["timeout", "-k", "1s", "12s", "gcc", "-O0", "-g", "-Wall", *instrumentation,
             "/work/main.c", "-pthread", "-o", "/work/app"],
            stdout_limit=4_000,
            stderr_limit=4_000,
        )
        comp_out = comp_res.stdout + comp_res.stderr
        if comp_res.exit_code != 0:
            if comp_res.exit_code in (124, 137):
                comp_out = (comp_out + "\n编译超过时间限制。").strip()
            return SandboxResult(
                status="COMPILE_ERROR",
                compile_output=comp_out[:4000],
                exit_code=comp_res.exit_code,
            )

        # strace 以独立身份保存轨迹，学生程序通过 -u 以 runner 身份执行。
        run_res = _exec_bounded(
            container,
            [
                "bash",
                "-c",
                'export ASAN_OPTIONS=detect_leaks=0; exec timeout -k 1s "$1" strace -f -tt -T '
                "-e trace=process,file,memory,ipc,desc,signal,futex,clock_nanosleep,nanosleep "
                "-u runner -o /mnt/trace.log /work/app < /work/input.txt",
                "sandbox-runner",
                f"{timeout}s",
            ],
            stdout_limit=8_000,
            stderr_limit=4_000,
            user="0:0",
        )
        exit_code = run_res.exit_code
        timed_out = exit_code in (124, 137)

        trace_res = _exec_bounded(
            container,
            ["timeout", "-k", "1s", "2s", "head", "-c", "120001", "--", "/mnt/trace.log"],
            stdout_limit=120_000,
            stderr_limit=1_000,
            user="0:0",
        )
        if trace_res.exit_code != 0 or not trace_res.stdout:
            return SandboxResult(
                status="SANDBOX_ERROR",
                compile_output=comp_out[:2000],
                stdout=run_res.stdout,
                stderr=(run_res.stderr + "\n未能取得 strace 运行轨迹。").strip(),
                exit_code=exit_code,
                timed_out=timed_out,
            )

        status = "TIMEOUT" if timed_out else ("OK" if exit_code == 0 else "RUNTIME_ERROR")
        stderr = run_res.stderr
        if run_res.stdout_truncated:
            stderr = (stderr + "\n标准输出超过 8000 字节，已截断。").strip()
            if status == "OK":
                status = "RUNTIME_ERROR"
        return SandboxResult(
            status=status,
            compile_output=comp_out[:2000],
            stdout=run_res.stdout,
            stderr=stderr,
            exit_code=exit_code,
            timed_out=timed_out,
            raw_strace=trace_res.stdout,
            trace_truncated=trace_res.stdout_truncated,
        )
    except DockerException as exc:
        return SandboxResult(status="SANDBOX_ERROR", stderr=f"Docker 沙箱调用失败: {exc}")
    finally:
        if container is not None:
            try:
                container.remove(force=True)
            except DockerException:
                pass
        if client is not None:
            client.close()
