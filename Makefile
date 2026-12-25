# 国药云智开发、验证与部署入口。

.PHONY: help config config-upgrade test-config-version check check-agent-guidance openapi-check openapi-types install extension-install extension-upgrade extension-list extension-enable extension-disable extension-remove setup doctor support-bundle detect-thread-boundaries detect-blocking-io dev dev-daemon dev-multi dev-multi-check dev-multi-down start start-daemon nginx stop up down prod-logs clean docker-init docker-start docker-stop docker-logs docker-logs-frontend docker-logs-gateway docker-logs-redis setup-sandbox

BASH ?= bash
BACKEND_UV_RUN = cd backend && uv run

# Windows 下通过 Git Bash 执行仓库的 Shell 脚本。
ifeq ($(OS),Windows_NT)
    SHELL := cmd.exe
    PYTHON ?= python
    RUN_SHELL_SCRIPT = call scripts\run-with-git-bash.cmd
else
    PYTHON ?= python3
    # 显式调用解释器，使从压缩包解压后丢失可执行位的脚本仍能运行。
    RUN_SHELL_SCRIPT = $(BASH)
endif

FRONTEND_PNPM = $(PYTHON) ../scripts/pnpm.py
# 何 `make clean` 删除。与其帮助行和删除通知共享。
RUNTIME_DATA_CONTENTS = database, users, threads, uploads, memory, secrets

help:
	@echo "Sinopharm Development Commands:"
	@echo "  make setup           - Interactive setup wizard (recommended for new users)"
	@echo "  make doctor          - Check configuration and system requirements"
	@echo "  make support-bundle  - Create a redacted issue summary, AI draft, and evidence bundle"
	@echo "  make config          - Generate local config files (aborts if config already exists)"
	@echo "  make config-upgrade  - Merge new fields from config.example.yaml into config.yaml"
	@echo "  make test-config-version - Run config upgrade tests with the public uv index"
	@echo "  make check           - Check if all required tools are installed"
	@echo "  make check-agent-guidance - Validate scoped AGENTS.md file and chain budgets"
	@echo "  make detect-thread-boundaries - Inventory backend executor/thread/event-loop boundaries"
	@echo "  make detect-blocking-io        - Inventory blocking IO that may block the backend event loop"
	@echo "  make install         - Install all dependencies (frontend + backend + pre-commit hooks)"
	@echo "  make extension-install SOURCE=... - Install and enable a trusted Python extension"
	@echo "  make extension-upgrade SOURCE=... - Replace an installed extension and keep its config"
	@echo "  make extension-list              - List configured Python extensions"
	@echo "  make extension-enable NAME=...   - Enable an installed extension"
	@echo "  make extension-disable NAME=...  - Disable an extension without uninstalling it"
	@echo "  make extension-remove NAME=...   - Uninstall a managed extension"
	@echo "  make setup-sandbox   - Pre-pull sandbox container image (recommended)"
	@echo "  make dev             - Start all services in development mode (with hot-reloading)"
	@echo "  make dev-daemon      - Start dev services in background (daemon mode)"
	@echo "  make start           - Start all services in production mode (optimized, no hot-reloading)"
	@echo "  make start-daemon    - Start prod services in background (daemon mode)"
	@echo "  make nginx           - Start nginx alone in the foreground (local dev config)"
	@echo "  make stop            - Stop all running services"
	@echo "  make dev-multi       - Start two Gateways as a local multi-instance cluster (Postgres + Redis in Docker)"
	@echo "  make dev-multi-check - Run the cross-instance checks against that pair"
	@echo "  make dev-multi-down  - Stop the pair and delete its containers and data"
	@echo "  make clean           - Stop local services and DELETE local runtime data (backend/.deer-flow: $(RUNTIME_DATA_CONTENTS)) and logs"
	@echo ""
	@echo "Docker Production Commands:"
	@echo "  make up              - Build and start production Docker services (localhost:2026)"
	@echo "  make prod-verify     - 校验生产组合，启用集群沙箱时追加 SC_WITH_PROVISIONER=1"
	@echo "  make prod-doctor     - 执行生产配置校验和环境诊断"
	@echo "  make prod-up         - 校验通过后启动已固定摘要的镜像"
	@echo "  make prod-upgrade    - 校验并拉取已固定摘要的镜像，再更新服务"
	@echo "  make prod-backup     - 加密备份指定 SQLite 数据库"
	@echo "  make prod-restore-test - 解密并核验备份，不覆盖现有数据库"
	@echo "  make prod-logs       - 查看生产服务日志"
	@echo "  make down            - Stop and remove production Docker containers"
	@echo ""
	@echo "Docker Development Commands:"
	@echo "  make docker-init     - Pull the sandbox image"
	@echo "  make docker-start    - Start Docker services (mode-aware from config.yaml, localhost:2026)"
	@echo "  make docker-stop     - Stop Docker development services"
	@echo "  make docker-logs     - View Docker development logs"
	@echo "  make docker-logs-frontend - View Docker frontend logs"
	@echo "  make docker-logs-gateway - View Docker gateway logs"
	@echo "  make docker-logs-redis - View Docker Redis logs"

## 设置和诊断
setup:
	@$(BACKEND_UV_RUN) python ../scripts/setup_wizard.py

doctor:
	@$(BACKEND_UV_RUN) python ../scripts/doctor.py

support-bundle:
	@$(BACKEND_UV_RUN) python ../scripts/support_bundle.py --include-doctor

detect-thread-boundaries:
	@$(BACKEND_UV_RUN) python ../scripts/detect_thread_boundaries.py --json-output ../.deer-flow/thread-boundary-inventory.json

detect-blocking-io:
	@$(MAKE) -C backend detect-blocking-io

config:
	@$(PYTHON) ./scripts/configure.py

config-upgrade:
	@$(RUN_SHELL_SCRIPT) ./scripts/config-upgrade.sh

test-config-version:
	@$(RUN_SHELL_SCRIPT) ./scripts/test-config-version.sh

# 检查所需工具
check:
	@$(PYTHON) ./scripts/check.py

check-agent-guidance:
	@$(PYTHON) ./scripts/check_agent_guidance.py

openapi-check:
	@$(BACKEND_UV_RUN) python scripts/export_openapi.py --verify --check-ts ../frontend/src/core/api/openapi-contract.ts

openapi-types:
	@$(BACKEND_UV_RUN) python scripts/export_openapi.py --verify --ts-output ../frontend/src/core/api/openapi-contract.ts

# 安装所有依赖关系
install:
	@echo "Installing backend dependencies..."
	@cd backend && uv sync --locked
	@echo "Installing frontend dependencies..."
	@cd frontend && $(FRONTEND_PNPM) install
	@echo "Installing pre-commit hooks..."
	@uv tool install pre-commit
	@uv tool run pre-commit install --overwrite
	@echo "✓ All dependencies installed"
	@echo ""
	@echo "=========================================="
	@echo "  Optional: Pre-pull Sandbox Image"
	@echo "=========================================="
	@echo ""
	@echo "If you plan to use Docker/Container-based sandbox, you can pre-pull the image:"
	@echo "  make setup-sandbox"
	@echo ""

extension-install: export DEER_FLOW_EXTENSION_SOURCE := $(value SOURCE)
extension-install:
	$(if $(and $(filter command line,$(origin SOURCE)),$(strip $(value SOURCE))),,$(error usage: make extension-install SOURCE=<package|git-url|dir>))
	@cd backend && uv run --frozen --no-group extensions sinopharm extensions install --source-env __sinopharm_extension_source__

extension-upgrade: export DEER_FLOW_EXTENSION_SOURCE := $(value SOURCE)
extension-upgrade:
	$(if $(and $(filter command line,$(origin SOURCE)),$(strip $(value SOURCE))),,$(error usage: make extension-upgrade SOURCE=<package|git-url|dir>))
	@cd backend && uv run --frozen --no-group extensions sinopharm extensions upgrade --source-env __sinopharm_extension_source__

extension-list:
	@cd backend && uv run --frozen --no-group extensions sinopharm extensions list

extension-enable: export DEER_FLOW_EXTENSION_NAME := $(value NAME)
extension-enable:
	$(if $(and $(filter command line,$(origin NAME)),$(strip $(value NAME))),,$(error usage: make extension-enable NAME=<extension>))
	@cd backend && uv run --frozen --no-group extensions sinopharm extensions enable --name-env __sinopharm_extension_name__

extension-disable: export DEER_FLOW_EXTENSION_NAME := $(value NAME)
extension-disable:
	$(if $(and $(filter command line,$(origin NAME)),$(strip $(value NAME))),,$(error usage: make extension-disable NAME=<extension>))
	@cd backend && uv run --frozen --no-group extensions sinopharm extensions disable --name-env __sinopharm_extension_name__

extension-remove: export DEER_FLOW_EXTENSION_NAME := $(value NAME)
extension-remove:
	$(if $(and $(filter command line,$(origin NAME)),$(strip $(value NAME))),,$(error usage: make extension-remove NAME=<extension>))
	@cd backend && uv run --frozen --no-group extensions sinopharm extensions remove --name-env __sinopharm_extension_name__

# 推前沙箱 Docker 图像(可选但推荐)
setup-sandbox:
	@$(RUN_SHELL_SCRIPT) ./scripts/setup-sandbox.sh

# 以开发模式启动所有服务( 带有热重装)
dev:
	@$(PYTHON) ./scripts/check.py
	@$(RUN_SHELL_SCRIPT) ./scripts/serve.sh --dev

# 以生产模式(并有优化)启动所有服务。
# SKIP_FRONTEND_BUILD=1 reuses the existing frontend build instead of running
# `next build`;参见脚本/ serve.sh -skip-fontend-build.
start:
	@$(PYTHON) ./scripts/check.py
	@$(RUN_SHELL_SCRIPT) ./scripts/serve.sh --prod $(if $(filter 1,$(SKIP_FRONTEND_BUILD)),--skip-frontend-build)

# 以守护进程模式( 背景) 启动所有服务
dev-daemon:
	@$(PYTHON) ./scripts/check.py
	@$(RUN_SHELL_SCRIPT) ./scripts/serve.sh --dev --daemon

# 以守护进程模式( 背景) 启动 prod 服务
start-daemon:
	@$(PYTHON) ./scripts/check.py
	@$(RUN_SHELL_SCRIPT) ./scripts/serve.sh --prod --daemon $(if $(filter 1,$(SKIP_FRONTEND_BUILD)),--skip-frontend-build)

# 以本地 dev 配置在前景中单独启动 nginx
nginx:
	@$(RUN_SHELL_SCRIPT) ./scripts/nginx.sh

# 停止所有服务
stop:
	@$(RUN_SHELL_SCRIPT) ./scripts/serve.sh --stop

# 2 网关关于共享 Postgres, Redis 和 DEER_FLOW_HOME (scripts/ dev_multi_instance.sh -- -- 帮助)
dev-multi:
	@$(RUN_SHELL_SCRIPT) ./scripts/dev_multi_instance.sh up

dev-multi-check:
	@$(RUN_SHELL_SCRIPT) ./scripts/dev_multi_instance.sh check

dev-multi-down:
	@$(RUN_SHELL_SCRIPT) ./scripts/dev_multi_instance.sh down

# 清理:删除本地运行时数据， 而不仅仅是临时文件。
# 守护者在停止前会运行， 否则会停止运行堆栈沙箱。
clean:
	@$(RUN_SHELL_SCRIPT) ./scripts/check-data-not-in-use.sh
	@$(MAKE) --no-print-directory stop
	@echo "Deleting local runtime data in backend/.deer-flow ($(RUNTIME_DATA_CONTENTS)) and logs/*.log..."
	@-rm -rf backend/.deer-flow 2>/dev/null || true
	@-rm -rf logs/*.log 2>/dev/null || true
	@echo "✓ Cleanup complete"

# ==========================================
# Docker 发展指挥部。
# ==========================================

# 初始化 Docker 容器并安装依赖性
docker-init:
	@$(RUN_SHELL_SCRIPT) ./scripts/docker.sh init

# 启动 Docker 发展环境
docker-start:
	@$(RUN_SHELL_SCRIPT) ./scripts/docker.sh start

# 停止 Docker 开发环境
docker-stop:
	@$(RUN_SHELL_SCRIPT) ./scripts/docker.sh stop

# 视图 Docker 开发日志
docker-logs:
	@$(RUN_SHELL_SCRIPT) ./scripts/docker.sh logs

# 视图 Docker 开发日志
docker-logs-frontend:
	@$(RUN_SHELL_SCRIPT) ./scripts/docker.sh logs --frontend
docker-logs-gateway:
	@$(RUN_SHELL_SCRIPT) ./scripts/docker.sh logs --gateway
docker-logs-redis:
	@$(RUN_SHELL_SCRIPT) ./scripts/docker.sh logs --redis

# ==========================================
# 生产 Docker
# ==========================================

# 建设和启动生产服务
up:
	@$(RUN_SHELL_SCRIPT) ./scripts/deploy.sh

# 停止和拆除生产容器
down:
	@$(RUN_SHELL_SCRIPT) ./scripts/deploy.sh down

# 查看生产容器日志。
prod-logs:
	@$(RUN_SHELL_SCRIPT) ./scripts/docker.sh logs --prod


# 生产组合独立于本地构建流程。默认使用 Docker 插件，也可指定 COMPOSE=docker-compose。
.PHONY: prod-verify prod-doctor prod-up prod-upgrade prod-backup prod-restore-test
COMPOSE ?= docker compose
PROD_FILES =
ifneq ($(strip $(SC_RELEASE_ENV_FILE)),)
    PROD_FILES += --env-file "$(SC_RELEASE_ENV_FILE)"
endif
PROD_FILES += -f docker/docker-compose.yaml -f docker/docker-compose.production.yaml
ifeq ($(SC_WITH_PROVISIONER),1)
    PROD_FILES += -f docker/docker-compose.provisioner.yaml -f docker/docker-compose.production.provisioner.yaml
endif
ifeq ($(SC_WITH_DM),1)
    PROD_FILES += -f docker/docker-compose.dm-tls.yaml
endif

prod-verify:
	@$(COMPOSE) $(PROD_FILES) config --format json | $(PYTHON) deploy/verify_release.py

prod-doctor: prod-verify doctor

prod-up: prod-verify
	@$(COMPOSE) $(PROD_FILES) up -d --no-build --wait

prod-upgrade: prod-verify
	@$(COMPOSE) $(PROD_FILES) pull
	@$(COMPOSE) $(PROD_FILES) up -d --no-build --wait

prod-backup:
	@$(PYTHON) backend/scripts/secure_sqlite_backup.py backup "$(SC_SQLITE_SOURCE)" "$(SC_BACKUP_FILE)"

prod-restore-test:
	@$(PYTHON) backend/scripts/secure_sqlite_backup.py verify "$(SC_BACKUP_FILE)"
