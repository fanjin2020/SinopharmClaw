# Apple Container Support

SinopharmClaw now supports Apple Container as the preferred container runtime on macOS, with automatic fallback to Docker.

## Overview

Starting with this version, SinopharmClaw automatically detects and uses Apple Container on macOS when available, falling back to Docker when:
- Apple Container is not installed
- Running on non-macOS platforms
- A restricted sandbox network mode is configured
- Managed Docker sandboxes need startup reconciliation

This provides better performance on Apple Silicon Macs while maintaining compatibility across all platforms.

## Benefits

### On Apple Silicon Macs with Apple Container:
- **Better Performance**: Native ARM64 execution without Rosetta 2 translation
- **Lower Resource Usage**: Lighter weight than Docker Desktop
- **Native Integration**: Uses macOS Virtualization.framework

### Fallback to Docker:
- Full backward compatibility
- Works on all platforms (macOS, Linux, Windows)
- No configuration changes needed

## Requirements

### For Apple Container (macOS only):
- macOS 15.0 or later
- Apple Silicon (M1/M2/M3/M4)
- Apple Container CLI installed

### Installation:
```bash
# 从 GitHub 版下载
# https://github.com/apple/container/releases

# 验证安装
container --version

# 开始服务
container system start
```

### For Docker (all platforms):
- Docker Desktop or Docker Engine

## How It Works

### Automatic Detection

The `LocalContainerBackend` automatically detects the available container runtime:

1. On macOS with open sandbox networking: Try `container --version`
   - Success and no managed Docker sandboxes → Use Apple Container
   - Managed Docker sandboxes found → Keep Docker so they remain visible to startup reconciliation
   - Failure → Fall back to Docker

2. With restricted sandbox networking or on other platforms: Use Docker directly

### Runtime Differences

Both runtimes use nearly identical command syntax:

**Container Startup:**
```bash
# 苹果集装箱
container run --rm -d -p 8080:8080 -v /host:/container -e KEY=value image

# Docker
docker run --rm -d -p 8080:8080 -v /host:/container -e KEY=value image
```

**Container Cleanup:**
```bash
# 苹果集装箱(有--rm旗)
container stop <id>  # 应付--rm的自动搬走

# Docker (with --rm flag)
docker stop <id>     # 应付--rm的自动搬走
```

### Implementation Details

The implementation is in `backend/packages/harness/sinopharm/community/aio_sandbox/local_backend.py`:

- `_detect_runtime()`: Detects available runtime at startup
- `_start_container()`: Uses detected runtime, skips Docker-specific options for Apple Container
- `_stop_container()`: Uses appropriate stop command for the runtime

## Configuration

No configuration changes are needed! The system works automatically.

However, you can verify the runtime in use by checking the logs:

```
INFO:sinopharm.community.aio_sandbox.local_backend:Detected Apple Container: container version 0.1.0
INFO:sinopharm.community.aio_sandbox.local_backend:Starting container using container: ...
```

Or for Docker:
```
INFO:sinopharm.community.aio_sandbox.local_backend:Apple Container not available, falling back to Docker
INFO:sinopharm.community.aio_sandbox.local_backend:Starting container using docker: ...
```

## Container Images

Both runtimes use OCI-compatible images. The default image works with both:

```yaml
sandbox:
  use: sinopharm.community.aio_sandbox:AioSandboxProvider
  image: enterprise-public-cn-beijing.cr.volces.com/vefaas-public/all-in-one-sandbox:latest  # 默认图像
```

Make sure your images are available for the appropriate architecture:
- ARM64 for Apple Container on Apple Silicon
- AMD64 for Docker on Intel Macs
- Multi-arch images work on both

### Pre-pulling Images (Recommended)

**Important**: Container images are typically large (500MB+) and are pulled on first use, which can cause a long wait time without clear feedback.

**Best Practice**: Pre-pull the image during setup:

```bash
# 从工程根
make setup-sandbox
```

This command will:
1. Read the configured image from `config.yaml` (or use default)
2. Detect available runtime (Apple Container or Docker)
3. Pull the image with progress indication
4. Verify the image is ready for use

**Manual pre-pull**:

```bash
# 使用苹果容器
container image pull enterprise-public-cn-beijing.cr.volces.com/vefaas-public/all-in-one-sandbox:latest

# 使用 Docker
docker pull enterprise-public-cn-beijing.cr.volces.com/vefaas-public/all-in-one-sandbox:latest
```

If you skip pre-pulling, the image will be automatically pulled on first agent execution, which may take several minutes depending on your network speed.

## Cleanup Scripts

The project includes a unified cleanup script that handles both runtimes:

**Script:** `scripts/cleanup-containers.sh`

**Usage:**
```bash
# 清理所有 SinopharmClaw 沙箱集装箱
./scripts/cleanup-containers.sh deer-flow-sandbox

# 自定义前缀
./scripts/cleanup-containers.sh my-prefix
```

**Makefile Integration:**

All cleanup commands in `Makefile` automatically handle both runtimes:
```bash
make stop   # 停止所有服务并清理容器
make clean  # 并删除本地运行时数据( 后端/ 鹿流) 和日志
```

## Testing

Test the macOS runtime selection logic:

```bash
cd backend
uv run python -m pytest \
  tests/test_aio_sandbox_local_backend.py::test_darwin_open_keeps_docker_to_reconcile_restricted_sandbox \
  tests/test_aio_sandbox_local_backend.py::test_darwin_open_uses_apple_container_without_managed_docker_sandboxes \
  -q
```

These tests mock the runtime commands and require neither Docker nor the Apple Container service.

## Troubleshooting

### Apple Container not detected on macOS

1. Check if installed:
   ```bash
   which container
   container --version
   ```

2. Check if service is running:
   ```bash
   container system start
   ```

3. Check logs for detection:
   ```bash
   # 在应用程序日志中查找检测消息
   grep "container runtime" logs/*.log
   ```

### Containers not cleaning up

1. Manually check running containers:
   ```bash
   # 苹果集装箱
   container list

   # Docker
   docker ps
   ```

2. Run cleanup script manually:
   ```bash
   ./scripts/cleanup-containers.sh deer-flow-sandbox
   ```

### Performance issues

- Apple Container should be faster on Apple Silicon
- If experiencing issues, you can force Docker by temporarily renaming the `container` command:
   ```bash
   # 临时工作----不建议永久使用
   sudo mv /opt/homebrew/bin/container /opt/homebrew/bin/container.bak
   ```

## References

- [Apple Container GitHub](https://github.com/apple/container)
- [Apple Container Documentation](https://github.com/apple/container/blob/main/docs/)
- [OCI Image Spec](https://github.com/opencontainers/image-spec)
