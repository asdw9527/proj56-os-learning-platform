# Proj56 操作系统实验工作台

学生在浏览器提交 C 代码。平台在受限 Linux 容器中编译运行，按用例比较结果，并用 strace 事件核对可观测的系统行为。学生可以从判分或分层提示跳转到对应事件。教师可以按实验和问题筛选提交，回看同一份结果。

## 评测流程

```mermaid
flowchart LR
    A["学生提交 C 程序"] --> B["按用例在独立容器内编译运行"]
    B --> C["解析 strace 和程序输出"]
    C --> D["规则判分并生成证据链接"]
    D --> E["保存结果与规则提示"]
    E --> F["模型补充原理与排查方向"]
    F --> G["学生查看分层提示"]
    E --> H["教师筛选并回看提交"]
```

每个用例的容器默认断网，根文件系统只读，并限制内存、CPU、进程数和运行时间。学生程序以普通用户运行，strace 在容器内以独立身份保存轨迹。并发上限按单个后端进程计算，默认允许同时运行 4 个沙箱。

## 启动

需要支持 Linux 容器的 Docker Engine、Docker Compose v2 和 Python 3。建议在独立的 Linux 虚拟机或 WSL2 环境演示。

```bash
cp .env.example .env
docker compose up --build -d
```

打开 [学生工作台](http://127.0.0.1:8000/)。端口冲突时，在 `.env` 中指定 `PLATFORM_PORT`。设置 `TEACHER_TOKEN` 后可进入教师视图。正式部署请使用自己的数据库配置和口令，示例配置供独立本地演示使用。评测后端使用 Docker 控制接口，建议放在专用工作节点。 [接口文档](http://127.0.0.1:8000/docs)

启动失败时运行 `docker compose ps -a` 检查数据库和沙箱构建的状态，再运行 `docker compose logs --tail=80 backend db sandbox-builder` 查看日志。服务就绪后，`/health` 会返回数据库状态和配置的沙箱镜像名。

启用在线反馈时，在 `.env` 设置 `LLM_BASE_URL`、`LLM_MODEL` 和 `LLM_API_KEY`，重建后端容器。使用兼容的 `/chat/completions` 接口。对于未通过的提交，题目所需的运行事实由平台先生成，模型仅接收用例标识、判分结论和关联事件摘要。配置为空、请求失败或回复无法通过格式和证据校验时，页面显示本地规则提示。 [环境变量示例](.env.example)

## 实验与判分范围

- 进程创建与回收按 PID 对照子进程写入、父进程回收、父进程写入这三个事件。
- 线程互斥和双锁顺序验证线程创建、不同输入下的输出及运行是否按时完成。等待轨迹提供排查线索，锁获取顺序和临界区需要结合源码分析。
- 动态内存实验覆盖正常、空数组、单元素和最大输入。评测编译启用 AddressSanitizer、UndefinedBehaviorSanitizer，释放和置空仍需源码检查。
- 文件描述符和管道包含短文本、长文本和空行，核对描述符、偏移、EOF、关闭等实际行为。
- 轮转调度用确定性输入核对 CPU 分配序列和各任务完成时刻。程序在用户态模拟调度规则。

## 三条演示路径

1. 在进程题下方加载「漏回收样例」，提交后看到输出通过、回收失败。点击判分旁的证据，核对实际漏回收的 PID。展开提示后，再运行「正确回收样例」观察同一个子进程创建、退出、回收的对应关系。
2. 选择双锁顺序实验，提交 [相反顺序等待示例](tests/fixtures/deadlock_opposite_lock_order.c)。对照不同 TID 的 futex 等待，再结合源码分析持有和申请顺序。文件与管道的多输入、RR 的调度边界也可通过下方一键验收复现。
3. 进入教师视图，按实验、状态或错误筛选，打开某次提交并回看学生看到的证据和提示。在线模型和本地规则均在提示区标出来源。

## 验收

```bash
python3 -m unittest discover -s tests -v
python3 scripts/smoke_test.py --no-cache
```

单元测试需要安装 `backend/requirements.txt`，通过模拟接口验证模型成功返回、超时和无效证据回退。部署验收创建独立的 Compose 项目、动态本地端口和新 PostgreSQL 库，提交正反例、复核教师记录并测量并发请求。验收后清理本次测试创建的容器和数据卷。常规复验可运行 `python3 scripts/smoke_test.py` 以复用 Docker 构建缓存。 [一键验收脚本](scripts/smoke_test.py)

在命令环境中设置 `LLM_BASE_URL`、`LLM_API_KEY` 和 `LLM_MODEL` 后，可运行 `python3 scripts/smoke_test.py --require-model` 验证模型对漏回收用例给出的提示及教师端保存结果。模型地址需要能从后端容器访问。

本地 WSL2 验收覆盖 7 个实验的 21 个容器用例、漏回收和双锁等待反例，以及教师筛选和历史回看。8 个并发进程实验请求均通过，沙箱并发上限为 4。真实模型验收使用本地 Ollama 和 Qwen 2.5 1.5B，核对了漏回收样例的证据引用和教师端保存结果。模型响应因配置和模型而异，格式或证据不合格的响应回退到本地提示。

## AI 辅助开发

本轮使用 Codex 协助修改评测、轨迹关联、教学提示和工作台代码，并生成测试和整理文档。验收运行了真实的容器评测和浏览器流程。平台运行时的模型反馈由另行配置的模型提供，分数由预设用例和观测规则计算。

## 代码位置

- [实验与用例](backend/app/problems.py) · [判分](backend/app/grading.py)
- [容器执行](backend/app/sandbox_runner.py) · [轨迹解析](backend/app/strace_parser.py) · [证据关联](backend/app/evidence.py)
- [学生与教师页面](backend/app/web/) · [模型与规则提示](backend/app/ai_tutor.py)
