# Proj56：基于云原生架构与 AI 协同的操作系统在线学习平台（最小可行骨架）

本项目为 2026 全国大学生计算机系统能力大赛（操作系统设计赛-西北区域赛）`proj56` 的最小可运行工程骨架，实现了：
- **容器化沙箱评测**：基于 Docker SDK 创建受限容器，限制 CPU、内存和进程数，并关闭网络。容器保留只读根文件系统，在可写的 tmpfs 工作区中接收源码、编译、运行并读取轨迹。
- **非侵入式 `strace` 观测与规则诊断**：自动过滤动态库加载噪声，提取失败系统调用、致命信号、超时阻塞点（如 `futex` 死锁、管道阻塞）与进程回收异常。
- **防剧透三级启发式 AI 反馈**：对接任意 OpenAI 兼容大模型接口（DeepSeek/Qwen/OpenAI 等），未配置 API Key 时自动降级为基于诊断标签的规则提示，确保随时可演示。
- **教学数据持久化与内置演示页**：支持 PostgreSQL（默认）或 SQLite，内置 5 类典型 OS 实验与极简 Web 演示台（访问 `http://localhost:8000`）。

## 项目目录结构

```text
proj56-os-learning-platform/
├── README.md
├── .env.example
├── docker-compose.yml
├── sandbox/
│   └── Dockerfile
├── backend/
│   ├── Dockerfile
│   ├── requirements.txt
│   └── app/
│       ├── __init__.py
│       ├── config.py
│       ├── database.py
│       ├── problems.py
│       ├── sandbox_runner.py
│       ├── strace_parser.py
│       ├── ai_tutor.py
│       └── main.py
└── tests/
    └── test_strace_parser.py
```

## 快速启动（Docker Compose）

1. 复制环境变量配置并填入你的大模型 API Key（留空也可先用本地规则反馈跑通演示）：
   ```bash
   cp .env.example .env
   ```
2. 一键构建沙箱镜像并启动 PostgreSQL 与 FastAPI 后端：
   ```bash
   docker compose up --build
   ```
3. 打开浏览器访问：
   - 极简在线演示页：`http://localhost:8000/`
   - OpenAPI 接口文档：`http://localhost:8000/docs`
   - 通过顶部「教师视图」查看各题通过率、提交筛选和历史轨迹。在 `.env` 中设置自己的 `TEACHER_TOKEN` 后重建容器，用同一口令进入教师视图。旧的提交详情和错误统计接口也使用 `X-Teacher-Token`。

## 运行离线单元测试（无需 Docker）

```bash
python3 -m unittest discover -s tests -v
```

## 验收进程创建与回收实验

1. 打开演示页，选择「多进程创建与回收」，在编辑器下展开「进程题演示样例」，加载正确回收样例并提交。三项检查应通过。在「运行轨迹」中点击创建和回收事件，核对返回的子进程 PID。
2. 加载漏回收样例并提交。「标准输出」和「创建子进程」应通过，「回收所有直接子进程」应失败。在「排查提示」中展开三层提示，并通过用例轨迹链接核对观测。

进程、文件描述符与管道实验结合退出状态、标准输出和 strace 行为判分。文件与管道各有三种输入，评测后可切换用例。线程和动态内存实验目前检查退出状态和标准输出。留空大模型 API Key 可以使用内置规则提示。
