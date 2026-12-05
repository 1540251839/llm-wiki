# Docker 本地单用户部署（基础版）

本版只将现有 ResearchWiki 工作台容器化，不拆分服务，不安装 Torch、BGE 或 Docling。使用 Python 3.11 CPU 镜像、FastAPI、SQLite 和本地 PDF.js。默认快速导入与 BM25 原文检索不需要模型；深度解读和生成式科研问答需要用户配置的模型 API。已有混合检索实验成绩不能直接视为本基础版的表现。

## 1. 安装与启动

建议 Docker Engine 28 或以上、Docker Compose v2（支持 `up --wait`）；Docker Desktop 使用 Linux 容器和默认 IPv4 bridge 网络。进入仓库目录：

```bash
docker compose up -d --build
docker compose ps
```

访问 http://127.0.0.1:8765/ 。首次启动自动在名为 workspace 的项目数据卷中创建工作区，不需要先执行 rw init。健康检查 http://127.0.0.1:8765/health 只检查服务及本地数据库，不请求大模型。

端口被占用时，从首次启动起使用相同的 Compose 项目名和端口，例如：

```bash
RW_HTTP_PORT=18765 docker compose up -d --build
```

端口变化也会改变浏览器 origin，目前浏览器保存的问答历史不会自动随端口迁移。停止用 `docker compose stop`，再次启动用 `docker compose up -d`。升级代码后运行 `docker compose up -d --build`，命名卷继续保留。首次升级前建议离线备份。不要使用 `down -v`、`volume rm` 或卷清理命令删除自己的研究库。

## 2. 数据与配置

应用以 UID/GID 10001 非 root 用户运行，固定容器内工作目录 /workspace。镜像根文件系统只读，临时文件写入 /tmp，整个科研工作区写入独立命名卷。不要多副本同时打开一个工作区；服务和离线维护共用独占锁。

| 路径（容器内） | 用途 |
| --- | --- |
| /workspace/raw/papers/ | 内容哈希绑定的原始论文 |
| /workspace/wiki/ | 四类知识页面、编译清单和个人 Markdown 记录 |
| /workspace/data/ | SQLite、索引、抽取、审核、实验、断点及研究笔记 |
| /workspace/config.yaml | 首次启动复制基础配置，后续不覆盖 |
| /workspace/schema/、purpose.md、logs/ | 结构规范、科研目的和日志 |
| /workspace/data/private/deepseek_api_key | 网页保存的本机密钥，权限 0600 |
| /workspace/.env | 可选其他兼容模型服务的本地配置 |

进入设置页保存 DeepSeek API Key，不需要把密钥放进 Dockerfile 或 Git 仓库。保存操作不调用模型；点击连接测试才会实际请求服务。也可在停止服务后，通过交互式命令设置密钥：

```bash
docker compose stop
docker compose run --rm --no-deps researchwiki set-key
docker compose up -d
```

删除本地保存的密钥使用网页或停机后的 `clear-key` 命令。修改持久化配置时停止服务，取出配置、在宿主机编辑后写回卷，保持 wiki.root 为 ./wiki、database.path 为 ./data/researchwiki.db，重新启动。基础配置中 vector.enabled 和 rerank.enabled 均为 false。不要误将仓库根目录的 config.yaml（默认启用本机 BGE）直接当作容器配置。当前版不提供 BGE 容器；后续单独验收增强版。

需要离线维护可使用：

```bash
docker compose stop
docker compose run --rm --no-deps researchwiki cli compile --dry-run
docker compose run --rm --no-deps researchwiki cli jobs
docker compose up -d
```

需要重编译、重建索引时使用同一入口的 `cli compile`、`cli build`。不自动调用模型重新抽取已有论文。不要在服务运行时使用 docker exec 启动第二套写入任务。

## 3. 离线备份与恢复

以下命令在 macOS/Linux/WSL 的 shell 中运行。停止服务，确保没有未结束的处理任务，然后备份整个固定路径工作区：

```bash
docker compose stop
umask 077
docker compose run --rm --no-deps -T researchwiki backup > researchwiki-backup.tar.gz
docker compose up -d
```

备份工具验证数据库与已索引原件的内容哈希。默认排除 .env、data/private，并拒绝含明显明文 API Key 的 config.yaml；资料、笔记、日志、研究内容本身仍属敏感数据，请私下保存。若明确需要连密钥一起备份，在 backup 后加 --include-secrets（档案未加密，务必妥善保管）。已有数据库、Wiki、抽取缓存不会自动清除。

恢复到新 Compose 项目及其独立命名卷，避免覆盖现有库。先停止原服务（若用同一宿主机端口），在新项目第一次启动 Web 之前执行 restore：

```bash
docker compose stop
docker compose -p researchwiki-restored run --rm --no-deps -T researchwiki restore < researchwiki-backup.tar.gz
docker compose -p researchwiki-restored up -d --wait
```

恢复只允许空工作卷；拒绝绝对路径、路径穿越、符号链接、特殊文件及根目录不匹配，先在卷内暂存并核验数据库和已索引原件，再发布数据。不要恢复来历不明的档案。恢复后检查原始 PDF、原文引用、Wiki、图谱、笔记和资料标签；默认恢复不含模型密钥，需要重新设置。原项目卷仍存在，切换回去前先停止恢复项目。

**原生 Python 版本的旧库迁移边界：** 现有数据库和部分缓存记录绝对路径。本版只保证从同样的 /workspace 容器工作区备份、恢复及升级，启动时拒绝明显属于其他根目录的活动原件或 Wiki 路径。不能直接复制旧库的 SQLite、Wiki 与缓存到卷里假装完成迁移。保留原生工作区备份；如果暂时需要新 Docker 库，可以重新导入原始论文，但这不等于迁移已有笔记、Claim 审核和知识历史。跨根目录迁移需要单独的路径重定位工具与真实库完整性验收。

问答历史目前仍由浏览器的 localStorage 管理，备份包含服务端研究笔记而不是浏览器对话缓存。

## 4. 本地访问安全边界

Compose 将 8765 端口发布到宿主机 127.0.0.1，容器内服务监听 0.0.0.0。应用没有登录系统，不允许公网发布、端口转发、反向代理、共享容器网络或 host 网络模式。容器启动读取 Linux 默认路由中唯一的私有 IPv4 gateway，仅接收本机回环或该确切网桥对端的请求，Host 必须是 localhost 或 127.0.0.1。Docker 模式关闭 Uvicorn 代理头解析，保留原设置写操作的明确操作头、同源检查，额外拒绝所有跨源写请求和非本地 Host。原生启动的既有保护不变。

不同 Docker Desktop/非默认网络的转发实现可能不符合此限制；如果访问返回 403，应先确认访问地址、默认 bridge 和 Docker 版本，不应通过放宽安全校验解决。离线配置密钥命令不要求 HTTP 转发。本版以 GitHub Linux runner 的实际 Compose 验收为准；macOS/Windows 真机需要另外验收，未承诺所有平台兼容。

## 5. 真实容器验收

GitHub Actions 的 docker-smoke 作业会实际构建镜像、启动 Compose，并执行 tools/docker_smoke.py：

- 确认仅回环端口发布、非 root 运行、健康检查及 PDF.js 资源可访问。
- HTTP 上传实际 PDF，检查导入、SQLite 原文索引、原文哈希与证据定位、Paper Wiki、图谱。
- 创建有原文证据的研究笔记和标签；核对拒绝恶意 Host、跨源写及缺失明确操作头，保存测试密钥（不向提供方发请求）。
- 拒绝服务运行期间的离线备份；移除容器后重建，确认 library_id、PDF、引用、Wiki、笔记、标签、配置及私有密钥保留。
- 停机备份，恢复到新的命名卷，重新检查研究数据和库身份，确认默认未包含密钥。

上述为验收流程而非预先声明通过结果。实际结果见对应 CI 运行；测试不调用真实付费模型、不测 BGE，也不等同于浏览器视觉验收或跨平台长期负载测试。
