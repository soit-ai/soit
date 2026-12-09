# SOIT 快速开始

本文档是 Phase 1 本地自托管环境的 Quickstart 路径，覆盖 Docker 启动、demo seed、smoke / regression 验证，以及 1.0 Quickstart 门槛需要保留的证据。

![SOIT 工作区截图](assets/hero.png)

## 启动本地环境

在仓库根目录执行：

```bash
cp .env.example .env
docker compose --env-file .env -f docker/docker-compose.yml up -d postgres redis minio vault migrate bootstrap api web knowledge-ingest-worker outbox-dispatcher scheduler
```

打开：

- Web UI：`http://localhost:5000`
- API base / API docs：`http://localhost:9200`

已经有 PostgreSQL、Redis 或其他基础设施？应用和内置基础设施拆成了独立的 Compose 文件，可以只启动缺少的部分，见 [Use Infrastructure You Already Run](../docker/README.md#use-infrastructure-you-already-run)。

使用 `.env` 中的 `BOOTSTRAP_ADMIN_EMAIL` 和 `BOOTSTRAP_ADMIN_PASSWORD` 登录。

整个部署是一个组织，由引导管理员拥有。同事自行注册后以成员身份加入该组织，并获得一个个人 workspace；可以在 **Settings → Team** 中按用户 ID 把他们加入共享 workspace，也可以通过邮件邀请，邀请链接会让对方注册后直接进入该 workspace。任何能访问注册页的人都能以这种方式加入，因此在他人可访问的部署上应设置 `ALLOW_PUBLIC_REGISTRATION=false`，此时邀请仍然有效。设置 `SINGLE_ORGANIZATION=false` 则每次注册都会创建一个独立的组织。

## 初始化 Demo 工作区

数据库迁移完成后，写入确定性的 Phase 1 demo 数据：

```bash
cd server
uv run python scripts/bootstrap_enterprise_mvp.py
```

该 seed 脚本是 idempotent 的，会创建或更新：

- sample Provider 和测试模型
- sample Knowledge，包含 `refund-policy.md`
- sample Agent，绑定模型、知识库和工具
- sample Workflow，用于 support ticket triage

如需更完整的 Observe、Task、Run、审批和失败状态 demo：

```bash
uv run python scripts/seed_enterprise_mvp_scenarios.py --reset
```

## 验证 Demo 链路

运行 Agent / Knowledge / Workflow 的后端 smoke 测试：

```bash
uv run pytest tests/integration/test_enterprise_agent_mvp.py -q
```

运行 support-ticket regression evaluator：

```bash
uv run python scripts/evaluate_support_ticket_regression.py --json-output ../artifacts/support-ticket-regression/report-current.json
```

报告应包含 citation evidence、tool-call evidence、child workflow run evidence、audit evidence 和 cost evidence。

## 手工 UI 检查

上方截图引用 `docs/assets/hero.png`，作为首屏视觉参考。随后检查：

1. ModelHub 展示 seed 的测试 Provider 和模型。
2. Knowledge 包含 seed 的 refund policy 文档。
3. Agent 能基于退款政策问题返回带引用的回答。
4. Workflow 能执行 support-ticket triage 链路。
5. Runs 与 Observe 展示 response events、run steps、tool calls、child workflow runs、costs、citations 和 audits。

## Docker Smoke 证据

在路线图中勾选 Docker / Quickstart 条目前，需要保留以下命令的新输出：

```bash
curl http://localhost:9200/health/ready
curl http://localhost:5000/
docker compose -f docker/docker-compose.yml ps knowledge-ingest-worker
docker compose -f docker/docker-compose.yml ps outbox-dispatcher
```

期望结果：API ready、Web 可访问，并且 `knowledge-ingest-worker` 与 `outbox-dispatcher` 均处于 healthy 或 running 状态。

复制 `docs/deployment/quickstart-deployment-evidence.example.json` 为 `docs/deployment/quickstart-deployment-evidence.json`，将所有 `evidenceRef` 替换为本次新输出后，在 `server/` 下开启仓库根目录校验：

```bash
uv run python scripts/verify_quickstart_deployment.py ../docs/deployment/quickstart-deployment-evidence.json --repo-root ..
```

验证器会要求完整 Docker service set、每个 service 的 healthy 状态与唯一 evidenceRef、10 分钟内启动、API/Web/worker health、demo seed、链路 A smoke、regression 输出证据、唯一 check evidenceRef，以及仓库根目录下真实存在的本地证据文件。

验证器要求完整 Docker 服务集、10 分钟内启动、API/Web/worker 健康证据、demo seed 证据、Chain A smoke 证据与 regression 输出证据。

## 数据库迁移路径

每个版本都支持全新安装，以及从上一个次版本原地升级；具体的 head 和支持范围写在 [`docs/releases/`](releases/) 的发布说明里。v1.8.0 的 head 是 `20261003110000`，v1.2.0 及之后版本的数据库（`20260927160000..20261003110000`）可以原地升级。详见[数据库迁移手册](release-migration.md)。

### 从运行 Milvus 的环境升级

早期版本会运行 `etcd` 和 `milvus` 容器，知识向量存放在 Milvus 中。Community 现在通过 pgvector 把向量存进 PostgreSQL；Milvus 改为 SOIT Enterprise 的可选后端。内置 `postgres` 服务使用 `pgvector/pgvector:pg15` 镜像，即带 `vector` 扩展的 PostgreSQL 15，因此现有的 `postgres_data` 数据卷可以直接打开。

向量不会自动迁移。升级后：

1. 从 `.env` 中删除 `VECTOR_BACKEND=milvus` 和 `MILVUS_*` 配置。旧的 `.env.example` 设置了 `VECTOR_BACKEND=milvus`，而没有任何已安装扩展提供的后端会被拒绝，错误码为 `VECTOR_BACKEND_UNAVAILABLE`。
2. 重建每个知识索引（在知识库中执行重建操作，或调用 `POST /api/v1/knowledge/{knowledge_id}/indexes/{index_id}/rebuild`），然后执行一次检索确认。重建之前，这些知识库的检索没有结果。
3. Compose 会把 `etcd` 和 `milvus` 容器报告为孤儿容器。在 quickstart 命令后加一次 `--remove-orphans` 即可删除它们，再用 `docker volume rm soit_etcd_data soit_milvus_data` 删除其数据。

如需继续使用 Milvus，请安装 SOIT Enterprise 并设置 `VECTOR_BACKEND=milvus`。

## 模型源支持

1.0 ModelHub provider 支持矩阵与真实凭据 spot-check 口径，见 [docs/model-provider-support.md](model-provider-support.md)。

1.0 Owner UI spot-check 与 Chain A/B 手工验收记录，复制 `docs/deployment/phase1-manual-acceptance-evidence.example.json` 为 `docs/deployment/phase1-manual-acceptance-evidence.json`，将所有 `evidenceRef` 替换为真实截图或命令输出后，在 `server/` 下开启仓库根目录校验：

```bash
uv run python scripts/verify_phase1_manual_acceptance.py ../docs/deployment/phase1-manual-acceptance-evidence.json --repo-root ..
```

手工验收验证器要求 route 截图 evidenceRef 唯一、每个 route 的 desktop/mobile viewport evidenceRef 唯一、Chain A/B 验收 evidenceRef 唯一；使用 `--repo-root` 时还会要求本地证据文件真实存在。
