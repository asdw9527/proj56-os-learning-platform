from dataclasses import dataclass


@dataclass(frozen=True)
class LabCase:
    id: str
    title: str
    stdin_data: str
    expected_stdout: str


@dataclass(frozen=True)
class OSProblem:
    id: str
    title: str
    category: str
    description: str
    expected_stdout: str
    stdin_data: str = ""
    starter_code: str = ""
    requires_child_reaping: bool = False
    cases: tuple[LabCase, ...] = ()
    objectives: tuple[str, ...] = ()
    requirements: tuple[str, ...] = ()
    checkpoints: tuple[str, ...] = ()
    reference_code: str = ""


def _line_case(case_id: str, title: str, line: str, prefix: str) -> LabCase:
    return LabCase(case_id, title, line + "\n", f"{prefix}={line}")


FILE_CASES = (
    _line_case("sample", "基本文件读写", "OS_FS_OK", "FILE"),
    _line_case("long_line", "含空格的长行", "Linux preserves these words. " * 3 + "End.", "FILE"),
    _line_case("empty_line", "空行与文件 EOF", "", "FILE"),
)
PIPE_CASES = (
    _line_case("sample", "父子进程传输短消息", "PING_IPC", "RECV"),
    _line_case("long_line", "含空格的多段消息", "A pipe is a byte stream. " * 4 + "End.", "RECV"),
    _line_case("empty_line", "无数据时读到 EOF", "", "RECV"),
)


PROCESS_REFERENCE_CODE = r'''#include <stdio.h>
#include <errno.h>
#include <sys/wait.h>
#include <unistd.h>

int main(void) {
    pid_t pid = fork();
    if (pid < 0) {
        perror("fork");
        return 1;
    }
    if (pid == 0) {
        printf("CHILD_DONE\n");
        return 0;
    }
    int status = 0;
    pid_t waited;
    do {
        waited = waitpid(pid, &status, 0);
    } while (waited == -1 && errno == EINTR);
    if (waited != pid || !WIFEXITED(status) || WEXITSTATUS(status) != 0) {
        return 1;
    }
    printf("PARENT_DONE\n");
    return 0;
}
'''


PROBLEMS: dict[str, OSProblem] = {
    "proc_fork_wait": OSProblem(
        id="proc_fork_wait",
        title="实验1：多进程创建与回收（fork & waitpid）",
        category="进程管理",
        description="使用 fork() 创建子进程输出 'CHILD_DONE'，父进程使用 waitpid() 正确回收子进程后输出 'PARENT_DONE'。",
        expected_stdout="CHILD_DONE\nPARENT_DONE",
        requires_child_reaping=True,
        objectives=("区分 fork 在父进程与子进程中的返回值", "理解等待、子进程退出与回收的顺序"),
        requirements=("子进程先输出 CHILD_DONE", "父进程回收直接子进程之后输出 PARENT_DONE"),
        checkpoints=("辨认系统轨迹中的创建记录和返回的子进程 PID", "对照 wait4 的完成记录，解释父进程何时可以继续"),
        reference_code=PROCESS_REFERENCE_CODE,
        starter_code=r'''#include <stdio.h>
#include <errno.h>
#include <sys/wait.h>
#include <unistd.h>

int main(void) {
    pid_t pid = fork();
    if (pid < 0) {
        perror("fork");
        return 1;
    }
    // TODO: 让子进程输出 CHILD_DONE 并退出。
    // TODO: 让父进程等待指定的子进程，检查结果后输出 PARENT_DONE。
    return 1;
}
''',
    ),
    "thread_mutex_sync": OSProblem(
        id="thread_mutex_sync",
        title="实验2：多线程共享计数与互斥",
        category="同步互斥",
        description="创建两个线程，各对共享计数器累加 10000 次。用互斥锁保护共享更新，等待两个线程结束后输出 'COUNT=20000'。",
        expected_stdout="COUNT=20000",
        objectives=("识别共享写入形成的临界区", "区分互斥锁和等待线程退出的作用"),
        requirements=("两个线程各完成 10000 次累加", "更新共享计数器时持有互斥锁", "等待两个线程都完成再输出"),
        checkpoints=("说明哪些读写需要放入临界区", "结合超时和阻塞轨迹排查忘记释放锁的情况"),
        starter_code=r'''#include <pthread.h>
#include <stdio.h>

pthread_mutex_t lock = PTHREAD_MUTEX_INITIALIZER;
int counter = 0;

void *worker(void *arg) {
    (void)arg;
    // TODO: 重复更新共享计数器，用互斥锁保护更新。
    return NULL;
}

int main(void) {
    // TODO: 创建两个工作线程、检查错误并等待它们结束。
    printf("COUNT=%d\n", counter);
    return 0;
}
''',
    ),
    "mem_safe_alloc": OSProblem(
        id="mem_safe_alloc",
        title="实验3：动态内存分配与越界防护",
        category="内存管理",
        description="动态分配整型数组存储 1..100 并求和，释放内存后将指针置空，输出 'SUM=5050'。",
        expected_stdout="SUM=5050",
        objectives=("理解动态内存的分配、访问和释放", "建立有效下标与循环边界之间的对应关系"),
        requirements=("检查分配结果后再访问内存", "填入 1 至 100 并求和", "释放内存后将指针置空"),
        checkpoints=("在运行前写出首个和最后一个有效下标", "分辨段错误给出的现象与具体越界位置"),
        starter_code=r'''#include <stdio.h>
#include <stdlib.h>

int main(void) {
    // TODO: 分配 100 个 int，检查分配结果。
    // TODO: 填充数组、求和并按题目格式输出。
    // TODO: 释放数组并清除指针。
    return 1;
}
''',
    ),
    "fs_fd_rw": OSProblem(
        id="fs_fd_rw",
        title="实验4：文件描述符读写与权限控制",
        category="文件系统",
        description="读入一行文本，去掉行末换行后写入 /work/demo.txt。将文件偏移重置到开头，从同一文件读到 EOF，最后输出 FILE=<读出的内容>。输入最多 120 个 ASCII 字符，可为空行。",
        expected_stdout=FILE_CASES[0].expected_stdout,
        stdin_data=FILE_CASES[0].stdin_data,
        cases=FILE_CASES,
        objectives=("理解文件描述符、访问模式和文件偏移", "区分读取数据、读取到 EOF、系统调用失败"),
        requirements=("用 open/openat 创建可读写文件，设置权限并截断", "写入文本后使用 lseek 回到开头", "从同一描述符读取到 EOF，关闭后输出"),
        checkpoints=("写入之后描述符的偏移在哪里？", "分别用长行与空行检查循环终止条件"),
        starter_code=r'''#include <fcntl.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>

int main(void) {
    char line[128];
    if (!fgets(line, sizeof line, stdin)) return 1;
    line[strcspn(line, "\n")] = '\0';

    // TODO: 创建文件并写入本行，注意检查返回值。
    // TODO: 重置文件偏移并读取到 EOF。
    // TODO: 关闭文件并按照题目格式输出读出的内容。
    return 1;
}
''',
    ),
    "ipc_pipe_comm": OSProblem(
        id="ipc_pipe_comm",
        title="实验5：匿名管道进程间通信（pipe）",
        category="进程通信",
        description="父进程通过匿名管道向子进程发送从标准输入读入的一行文本。去掉行末换行，输入最多 120 个 ASCII 字符，可为空行。子进程必须读取到 EOF，再输出 RECV=<读出的内容>。父进程回收子进程。",
        expected_stdout=PIPE_CASES[0].expected_stdout,
        stdin_data=PIPE_CASES[0].stdin_data,
        cases=PIPE_CASES,
        requires_child_reaping=True,
        objectives=("理解 fork 后父子进程各自持有的管道读端和写端", "理解关闭所有写端后，读端如何得到 EOF"),
        requirements=("父进程创建匿名管道并写入消息，然后关闭自己的两个端点", "子进程关闭继承的写端，读取直到返回 0，再关闭读端", "父进程等待并回收子进程"),
        checkpoints=("列出 fork 之后父子进程分别持有的两个描述符", "解释为什么空行仍然需要执行关闭和读取 EOF"),
        starter_code=r'''#include <stdio.h>
#include <string.h>
#include <sys/wait.h>
#include <unistd.h>

int main(void) {
    char line[128];
    if (!fgets(line, sizeof line, stdin)) return 1;
    line[strcspn(line, "\n")] = '\0';

    // TODO: 创建管道和子进程，区分父进程与子进程的分支。
    // TODO: 父进程写入消息并关闭端点，然后回收子进程。
    // TODO: 子进程关闭不用的端点，读取到 EOF，按要求输出。
    return 1;
}
''',
    ),
}
