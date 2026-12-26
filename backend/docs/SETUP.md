# Setup Guide

Quick setup instructions for SinopharmClaw.

## Configuration Setup

SinopharmClaw uses a YAML configuration file that should be placed in the **project root directory**.

### Steps

1. **Navigate to project root**:
   ```bash
   cd /path/to/sinopharm
   ```

2. **Copy example configuration**:
   ```bash
   cp config.example.yaml config.yaml
   ```

3. **Edit configuration**:
   ```bash
   # 备选案文A:设置环境变量(建议)
   export OPENAI_API_KEY="your-key-here"

   # 可选: 从另一个目录中运行时将工程根标定
   export SINOPHARM_PROJECT_ROOT="/path/to/sinopharm"

   # 备选案文B:直接编辑 config.yaml
   vim config.yaml  # 或您首选的编辑器
   ```

4. **Verify configuration in the backend environment**:
   Complete the [local development installation](../../CONTRIBUTING.md#option-2-local-development),
   including any extras required by your configuration (such as `postgres`).
   Run from the repository root. `--project backend` selects the installed
   backend environment while keeping relative configuration and runtime paths
   anchored to this directory; `--no-sync` retains its installed extras.

   ```bash
   uv run --no-sync --project backend python -c "from sinopharm.config import get_app_config; print('✓ Config loaded:', get_app_config().models[0].name)"
   ```

## Important Notes

- **Location**: `config.yaml` should be in `sinopharm/` (project root)
- **Git**: `config.yaml` is automatically ignored by git (contains secrets)
- **Runtime root**: Set `SINOPHARM_PROJECT_ROOT` if SinopharmClaw may start from outside the project root
- **Runtime data**: State defaults to `.deer-flow` under the project root; set `SINOPHARM_HOME` to move it
- **Skills**: Skills default to `skills/` under the project root; set `SINOPHARM_SKILLS_PATH` or `skills.path` to move them

## Configuration File Locations

The backend searches for `config.yaml` in this order:

1. Explicit `config_path` argument from code
2. `SINOPHARM_CONFIG_PATH` environment variable (if set)
3. `config.yaml` under `SINOPHARM_PROJECT_ROOT`, or the current working directory when `SINOPHARM_PROJECT_ROOT` is unset
4. Legacy backend/repository-root locations for monorepo compatibility

**Recommended**: Place `config.yaml` in project root (`sinopharm/config.yaml`).

## Sandbox Setup (Optional but Recommended)

If you plan to use Docker/Container-based sandbox (configured in `config.yaml` under `sandbox.use: sinopharm.community.aio_sandbox:AioSandboxProvider`), it's highly recommended to pre-pull the container image:

```bash
# 从工程根
make setup-sandbox
```

**Why pre-pull?**
- The sandbox image (~500MB+) is pulled on first use, causing a long wait
- Pre-pulling provides clear progress indication
- Avoids confusion when first using the agent

If you skip this step, the image will be automatically pulled on first agent execution, which may take several minutes depending on your network speed.

## Troubleshooting

### Config file not found

```bash
# 检查后端在寻找何处
cd /path/to/sinopharm
uv run --no-sync --project backend python -c "from sinopharm.config.app_config import AppConfig; print(AppConfig.resolve_config_path())"
```

If it can't find the config:
1. Ensure you've copied `config.example.yaml` to `config.yaml`
2. Verify you're in the project root, or set `SINOPHARM_PROJECT_ROOT`
3. Check the file exists: `ls -la config.yaml`

### Permission denied

```bash
chmod 600 config.yaml  # 从仓库根运行
```

## See Also

- [Configuration Guide](CONFIGURATION.md) - Detailed configuration options
- [Architecture Overview](../CLAUDE.md) - System architecture
