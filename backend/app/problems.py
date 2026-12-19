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
    assessment_scope: str = ""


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

COUNT_CASES = (
    LabCase("sample", "两线程各累加一万次", "10000\n", "COUNT=20000"),
    LabCase("single", "每线程只更新一次", "1\n", "COUNT=2"),
    LabCase("different_count", "变更循环次数", "307\n", "COUNT=614"),
)
MEMORY_CASES = (
    LabCase("sample", "计算前一百个正整数的和", "100\n", "SUM=5050"),
    LabCase("empty", "没有数组元素", "0\n", "SUM=0"),
    LabCase("single", "仅一个数组元素", "1\n", "SUM=1"),
    LabCase("upper_bound", "最大数组长度", "10000\n", "SUM=50005000"),
)
ROUND_ROBIN_CASES = (
    LabCase("sample", "时间片中与边界处到达", "3 2\n0 5\n1 2\n2 1\n", "RUN=1,1,2,2,3,1,1,1\nDONE=8,4,5"),
    LabCase("one_tick", "时间片为一个时刻，且同时到达", "3 1\n0 3\n0 2\n1 2\n", "RUN=1,2,3,1,2,3,1\nDONE=7,5,6"),
    LabCase("idle_gap", "首次到达之前和两次到达之间空闲", "2 5\n2 1\n5 2\n", "RUN=0,0,1,0,0,2,2\nDONE=3,7"),
    LabCase("unordered_arrivals", "任务到达次序有别于输入行序", "3 2\n3 1\n0 3\n0 2\n", "RUN=2,2,3,3,2,1\nDONE=6,5,4"),
)
LOCK_ORDER_CASES = (
    LabCase("sample", "两个工作线程各执行三次", "3\n", "DONE=6"),
    LabCase("single", "两个工作线程各执行一次", "1\n", "DONE=2"),
    LabCase("contention", "重复成对更新两个资源", "401\n", "DONE=802"),
)
SHARED_MEMORY_CASES = (
    LabCase("sample", "共享正整数", "21\n", "SHARED=42"),
    LabCase("zero", "共享零值", "0\n", "SHARED=0"),
    LabCase("negative", "共享负整数", "-19\n", "SHARED=-38"),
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
        assessment_scope="核对程序输出，并按 PID 检查子进程写入、父进程成功回收同一子进程、父进程写入的顺序。输出轨迹记录数据实际写入标准输出的时刻。",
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
        description="读入整数 n（1 至 10000）。创建两个线程，各对共享计数器累加 n 次。用互斥锁保护共享更新，等待两个线程结束后输出 COUNT=<最终计数>。",
        expected_stdout=COUNT_CASES[0].expected_stdout,
        stdin_data=COUNT_CASES[0].stdin_data,
        cases=COUNT_CASES,
        assessment_scope="检查各输入的计数与两个工作线程的创建轨迹。每线程更新一次的用例还会用 Helgrind 独立复核数据竞争和锁使用错误。临界区范围与未执行路径需结合源码分析。",
        objectives=("识别共享写入形成的临界区", "区分互斥锁和等待线程退出的作用"),
        requirements=("两个线程各完成 n 次累加", "更新共享计数器时持有互斥锁", "等待两个线程都完成再输出"),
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
    int iterations;
    if (scanf("%d", &iterations) != 1 || iterations < 1 || iterations > 10000)
        return 1;
    // TODO: 创建两个工作线程、检查错误并等待它们结束。
    // 将 iterations 传给两个线程，并在两个线程退出前保留它。
    printf("COUNT=%d\n", counter);
    return 0;
}
''',
    ),
    "mem_safe_alloc": OSProblem(
        id="mem_safe_alloc",
        title="实验3：动态内存分配与越界防护",
        category="内存管理",
        description="读入 n（0 至 10000）。动态分配容纳 n 个整数的数组，存储 1 至 n 并求和，输出 SUM=<结果>。空数组的和为 0。",
        expected_stdout=MEMORY_CASES[0].expected_stdout,
        stdin_data=MEMORY_CASES[0].stdin_data,
        cases=MEMORY_CASES,
        assessment_scope="检查编译产物中堆分配与释放函数的引用，测试普通、空数组、单元素及最大长度。ASan、UBSan 和 LeakSanitizer 复核运行中的内存错误。分配的数组是否实际用于求和、释放后指针是否置空需结合源码判断。",
        objectives=("理解动态内存的分配、访问和释放", "建立有效下标与循环边界之间的对应关系"),
        requirements=("对空数组返回 0", "检查分配结果后填入 1 至 n 并求和", "释放内存后将指针置空"),
        checkpoints=("在运行前写出首个和最后一个有效下标", "说明为什么一次合法的 malloc 未必对应新的 mmap"),
        starter_code=r'''#include <stdio.h>
#include <stdlib.h>

int main(void) {
    int n;
    if (scanf("%d", &n) != 1 || n < 0 || n > 10000)
        return 1;
    // TODO: 处理 n 为 0 的输入，再按需分配 n 个 int。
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
        description="读入一行文本，去掉行末换行后写入 /work/demo.txt。使用 O_RDWR、O_CREAT 和 O_TRUNC 打开文件，将写完后的偏移重置到开头，从同一文件读到 EOF，最后输出 FILE=<读出的内容>。输入最多 120 个 ASCII 字符，可为空行。",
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
        requirements=("父进程在 fork 前创建匿名管道，写入消息并关闭自己持有的两个端点", "子进程关闭持有的写端，在所有写端都关闭后读取到 EOF，再关闭读端", "父进程等待并回收子进程"),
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
    "sched_round_robin": OSProblem(
        id="sched_round_robin",
        title="实验6：轮转调度与时间片",
        category="处理机调度",
        description=(
            "在用户态模拟一颗 CPU 的轮转调度。第一行输入任务数 n（1 至 8）和时间片 q（1 至 8），"
            "随后 n 行各输入到达时刻（0 至 20）和所需 CPU 时刻数（1 至 8）。"
            "任务编号由输入行决定，从 1 开始。同一时刻到达的任务按编号入队。"
            "输出 RUN=<从时刻 0 开始每个时刻的任务编号，逗号分隔，空闲记 0> 和 "
            "DONE=<按任务编号列出的完成时刻，逗号分隔> 两行。"
        ),
        expected_stdout=ROUND_ROBIN_CASES[0].expected_stdout,
        stdin_data=ROUND_ROBIN_CASES[0].stdin_data,
        cases=ROUND_ROBIN_CASES,
        assessment_scope="自动比较模拟的 CPU 分配序列与任务完成时刻。运行轨迹展示模拟程序自身的系统调用。",
        objectives=("用就绪队列描述任务到达、运行与重新排队", "区分时间片结束与任务运行结束"),
        requirements=(
            "到达的新任务进入队尾，正在运行的任务继续使用剩余时间片",
            "每个时刻先收录新到达任务，再把上一时间片用完且尚未完成的任务放入队尾",
            "任务在时刻 t 使用最后一个 CPU 时刻后，完成时刻为 t+1",
        ),
        checkpoints=("逐时刻手工画出就绪队列，核对同到达时刻的排序", "比较时间片为 1 与大于任务所需时刻数的序列"),
        starter_code=r'''#include <stdio.h>

#define MAX_TASKS 8

struct task {
    int arrival;
    int remaining;
    int done;
};

int main(void) {
    struct task tasks[MAX_TASKS] = {0};
    int count, quantum;
    if (scanf("%d %d", &count, &quantum) != 2 ||
        count < 1 || count > MAX_TASKS || quantum < 1 || quantum > 8)
        return 1;
    for (int i = 0; i < count; i++) {
        if (scanf("%d %d", &tasks[i].arrival, &tasks[i].remaining) != 2)
            return 1;
    }
    // TODO: 维护就绪队列，记录每个时刻执行的任务。
    // TODO: 输出 RUN 和 DONE 两行。
    return 1;
}
''',
    ),
    "thread_lock_order": OSProblem(
        id="thread_lock_order",
        title="实验7：双锁顺序与循环等待",
        category="死锁与并发",
        description=(
            "读入 n（1 至 1000）。用两个 POSIX 互斥锁分别保护两个共享资源，创建两个工作线程。"
            "每个线程重复 n 次成对更新两个资源，各累加 1。每次更新需要同时持有两把锁。"
            "主线程回收两个工作线程，确认两个资源计数相同，再输出 DONE=<共同计数>。"
        ),
        expected_stdout=LOCK_ORDER_CASES[0].expected_stdout,
        stdin_data=LOCK_ORDER_CASES[0].stdin_data,
        cases=LOCK_ORDER_CASES,
        assessment_scope="自动检查输入对应的完成计数、主线程创建两个工作线程和在时限内完成。锁获取顺序和临界区由学习者结合源码检查。",
        objectives=("理解互斥锁持有与等待之间的依赖", "用统一加锁顺序消除这一场景的循环等待"),
        requirements=("两个工作线程使用同一锁顺序", "在同时持有两把锁时更新两个资源", "完成后释放两把锁并由主线程核对结果"),
        checkpoints=("用两线程相反获取锁的示例画出依赖环", "观察超时前多个线程的 futex 等待，并对照源码找到各自持有的锁"),
        starter_code=r'''#include <pthread.h>
#include <stdio.h>

static pthread_mutex_t lock_a = PTHREAD_MUTEX_INITIALIZER;
static pthread_mutex_t lock_b = PTHREAD_MUTEX_INITIALIZER;
static int resource_a;
static int resource_b;

static void *worker(void *arg) {
    int iterations = *(const int *)arg;
    for (int i = 0; i < iterations; i++) {
        // TODO: 两个线程按同样顺序获取锁。
        // TODO: 成对更新 resource_a、resource_b 后释放锁。
    }
    return NULL;
}

int main(void) {
    int iterations;
    if (scanf("%d", &iterations) != 1 || iterations < 1 || iterations > 1000)
        return 1;
    // TODO: 启动两个线程，并将 iterations 的地址传给它们。
    // TODO: 等待两个线程，核对两个资源后输出 DONE。
    return 1;
}
''',
    ),
    "mmap_shared_memory": OSProblem(
        id="mmap_shared_memory",
        title="实验8：匿名共享映射与进程通信",
        category="共享内存",
        description=(
            "读入整数 n（-1000 至 1000）。先用匿名 MAP_SHARED 和读写保护映射一段内存，"
            "将 n 存入映射，再通过 fork 创建子进程。子进程读取并把映射中的值乘以 2。"
            "父进程等待子进程成功结束，从映射读取结果，输出 SHARED=<结果> 并释放映射。"
        ),
        expected_stdout=SHARED_MEMORY_CASES[0].expected_stdout,
        stdin_data=SHARED_MEMORY_CASES[0].stdin_data,
        cases=SHARED_MEMORY_CASES,
        requires_child_reaping=True,
        assessment_scope="核对父进程建立共享映射、回收子进程、按映射地址和长度解除映射，以及回收后输出正确值。共享页中的普通内存读写需结合源码分析。",
        objectives=("理解 fork 对 MAP_SHARED 映射的继承", "说明父进程为什么需要等待子进程后再读取"),
        requirements=("用 mmap 建立可读写的匿名共享映射，并检查返回值", "由子进程修改共享值，父进程等待后读取", "用 munmap 释放映射"),
        checkpoints=("对比 MAP_PRIVATE 与 MAP_SHARED 的写入可见性", "在轨迹中核对 mmap 和 munmap 的地址、长度以及 wait 返回值"),
        starter_code=r'''#include <stdio.h>
#include <sys/mman.h>
#include <sys/wait.h>
#include <unistd.h>

int main(void) {
    int number;
    if (scanf("%d", &number) != 1 || number < -1000 || number > 1000)
        return 1;
    // TODO: 建立可在父子进程间共享的映射，写入 number。
    // TODO: 让子进程修改映射，父进程等待后读取并输出。
    // TODO: 解除映射并检查错误。
    return 1;
}
''',
    ),
}
