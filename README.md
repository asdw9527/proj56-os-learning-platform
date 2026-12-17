# Proj56 操作系统实验工作台

提交一段 C 程序，看看 Linux 实际做了什么。以进程实验为例，两份程序都能打印 `CHILD_DONE` 和 `PARENT_DONE`。打开运行轨迹，追踪同一个 PID，就能知道父进程是否等到了子进程。

[架构与运行边界](docs/architecture.md) · [AI 提示评测](docs/feedback.md) · [自动验收](scripts/smoke_test.py) · [部署配置](.env.example)

## 快速启动

使用支持 Linux 容器的 Docker Engine 和 Docker Compose v2。推荐在专用 Linux 虚拟机或 WSL2 中操作。第一次启动要下载编译器、strace 和 Valgrind。

```bash
# 在项目根目录执行。已有 .env 时保留原配置
test -f .env || cp .env.example .env
docker compose up --build
```

打开 [工作台](http://127.0.0.1:8000/) 或 [接口文档](http://127.0.0.1:8000/docs)。在 WSL2 中演示时保留前台终端，避免发行版闲置退出。常驻 Linux 主机可以加 `-d` 后台运行。以后再次启动可用 `docker compose up`。修改代码、依赖或升级旧版沙箱后请重新执行 `docker compose up --build`。

- 端口冲突可在 `.env` 中修改 `PLATFORM_PORT`。教师端需要单独设置 `TEACHER_TOKEN`，留空时关闭。请自行设置随机口令，保管好 `.env`。
- 默认使用 PostgreSQL。示例数据库用户和密码仅供本机演示。后端使用 Docker Socket，禁止把这个演示配置直接暴露在公网。
- 启用模型时设置 `LLM_BASE_URL`、`LLM_MODEL`、`LLM_API_KEY`，然后重新执行 `docker compose up`。地址需能从后端容器访问，并支持 `/chat/completions` 和 JSON 回复。默认等待上限为 8 秒，可用 `LLM_TIMEOUT_SEC` 调整。留空密钥也能完成全部判分和查看规则提示。
- [健康检查](http://127.0.0.1:8000/health) 查询数据库。[就绪检查](http://127.0.0.1:8000/ready) 还验证最小程序的编译、执行和轨迹，自检成功后缓存 60 秒。无法启动时检查 `docker compose ps -a` 和 `docker compose logs --tail=80 backend db sandbox-builder`。

## 三条演示路径

1. **同样的输出，不同的回收行为。** 进入实验 1，填一个演示编号，在「记下我的预测」中写下预期。加载「漏回收样例」并提交，点击未通过项旁的证据，对照创建、退出和回收事件。再提交「正确回收样例」，从「本机提交记录」切换两次结果。
2. **找到错误发生的位置。** 实验 2 加载「共享计数未加锁样例」，查看每线程更新一次的用例、Helgrind 提示及源码行。实验 3 可切换越界、整数溢出、泄漏。实验 5 观察写端未关时的读等待，实验 7 对照[相反锁序](backend/app/examples/deadlock_opposite_lock_order.c)的两个线程。实验 8 用私有映射样例检查共享标志。
3. **教师复盘。** 输入教师令牌，按提交者编号、实验、状态或错误筛选。打开提交，展开 `main.c`，对照当时的判分、提示来源和轨迹。用完后锁定教师视图。

![实机演示，预测、漏回收证据、正确回收与教师复盘](docs/demo.gif)

编辑器支持 Tab 和 Shift+Tab 调整缩进、Enter 自动缩进、Ctrl+Enter 提交、Esc 后按 Tab 离开。每个编号每道题在当前浏览器保留最近四次结果摘要和预测，总计最多 24 条，存储较大时提前淘汰。浏览器历史不保存源码，也不提供跨设备同步。共用电脑时请清理站点数据。

## 八个实验与 24 个正向用例

| 实验 | 用例数 | 平台检查什么 | 需要学生进一步分析什么 |
| --- | ---: | --- | --- |
| 1 进程创建与回收 | 1 | 父子输出、创建与回收 PID、写入与回收顺序 | 标准 I/O 缓冲的影响 |
| 2 线程互斥 | 3 | 两个工作线程、计数、单次更新用例的 Helgrind 复核 | 临界区范围及未执行路径 |
| 3 动态内存 | 4 | 正常、空、单元素、上界输入，ASan、UBSan 和独立泄漏检查 | 指针置空、所有清理路径 |
| 4 文件描述符 | 3 | 打开、截断标志、分段读写内容、偏移、EOF 与关闭 | 多次打开、权限与描述符复用 |
| 5 匿名管道 | 3 | 消息内容、读至 EOF、各自持有端点的关闭、回收 | 谁还持有写端，为什么仍在等 |
| 6 轮转调度 | 4 | 用户态模拟的 CPU 分配序列与完成时刻 | 入队次序与真实内核调度的区别 |
| 7 双锁顺序 | 3 | 工作线程、完成计数、超时与 futex 等待 | 锁持有关系是否构成循环等待 |
| 8 匿名共享映射 | 3 | 可读写共享映射、回收与输出时序、同址同长度解除映射 | 共享页里的普通读写无法直接由 strace 观测 |

## 如何验收

在上述 Docker 环境中使用 Python 3.11 或以上。建议创建独立的虚拟环境。

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r backend/requirements.txt
python -m unittest discover -s tests -v
python scripts/smoke_test.py
```

[GitHub Actions 配置](.github/workflows/ci.yml) 在推送和拉取请求时安装依赖、运行单测和 Compose 验收。脚本使用独立项目、随机本机端口和临时 PostgreSQL，结束时清理该轮资源。用 `--no-cache` 复核全量构建，或在当前终端导出三项模型配置后加 `--require-model` 验证漏回收提示及教师记录。后者需要有效模型服务，会产生模型调用。

2026 年 12 月 18 日在 WSL2 上完成 64 项单测和无缓存 Compose 验收，覆盖八题正反例、教师权限、流式返回、超时与主动退出码 124 的区别。混合压测在 4 个评测槽位上并发提交 8 个请求，覆盖进程、文件、内存、轮转调度，8 个全部通过。重建后这轮请求总耗时 7.88 秒，单请求中位数 3.01 秒。该结果仅描述这次运行，未测定最大吞吐量。公开演示前应在目标机器上重新验收。

## 实现位置与 AI 使用说明

- [评测入口](backend/app/main.py) · [容器执行](backend/app/sandbox_runner.py) · [实验与用例](backend/app/problems.py)
- [判分](backend/app/grading.py) · [轨迹](backend/app/strace_parser.py) · [诊断](backend/app/diagnostics.py) · [证据](backend/app/evidence.py)
- [师生页面](backend/app/web/) · [模型与规则提示](backend/app/ai_tutor.py) · [盲评材料生成](scripts/compare_feedback.py)

开发中使用 Codex 协助编写和调试代码、测试、文档及演示材料。运行时由用例和可观测行为确定判分，模型只补充原理和排查方向。提交比赛前应按赛事要求核对并记录团队分工、引用来源及 AI 使用情况。
