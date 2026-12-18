---
name: terraform-cli-setup
description: Terraform CLI 安装与初始化技能。检测本地 Terraform，询问安装偏好，预览并经用户确认后安装、初始化工作区或配置镜像。不负责 Provider 凭证配置，凭证在实际使用时由 terraform-skill 引导。
---

Category: setup

# Terraform CLI 安装与初始化

## 目标

- 检测本地是否已安装 `terraform`，未安装时协助用户选择安装方式
- 确保 `terraform version` 正常输出
- 引导完成 `terraform init` 初始化工作区
- 处理 Provider 下载、镜像配置等基础环境问题

> **关于 Provider 凭证配置**：各云厂商的凭证配置（AWS/Azure/GCP/阿里云等）不在本技能范围内。Provider 凭证在实际使用 Terraform 时按需配置，请参考 **terraform-skill** 中的 Provider 凭证配置引导。

## 何时触发此技能

- 用户首次使用 Terraform 相关功能
- 执行 `terraform` 命令报错 `command not found`
- `terraform init` 报 Provider 下载失败（网络/镜像问题）
- 用户主动要求安装或重新安装 Terraform
- 其他 Terraform 技能（terraform-skill）的前置依赖检查

## 完整流程

可以直接检查安装状态和可用工具。安装、初始化、修改配置或执行修复时，遵循以下流程：

1. **预览**。列出将执行的命令、需要的权限、目标路径和文件变更。
2. **确认**。只执行用户明确确认的步骤。用户拒绝或尚未确认时，停在预览。方案改变时，先展示差异并重新确认。

### 第 1 步：检测安装状态

在本技能目录运行以下命令，仅检测安装状态。若没有 Python，可用 `command -v terraform` 检查 PATH，再运行 `terraform version` 核对版本。

```bash
python scripts/setup_terraform.py --skip-install
```

- 找到 Terraform 时，核对输出的路径和版本。若只需确认可用性，到此结束；需要初始化时跳到第 3 步。
- 提示未安装且已跳过安装时，退出码为 `1`。进入第 2 步讨论方案，不要去掉 `--skip-install` 直接重试。

### 第 2 步：安装 Terraform

根据操作系统、架构和可用工具列出可行方案。若有多种选择，先询问用户偏好。例如在 Ubuntu 上，可询问“你希望添加软件源并用 `sudo` 通过 APT 安装，还是将 ZIP 解压到用户目录 `~/.local/bin`？”

即使只有一种方案，也要预览并确认。检查已有文件，明确说明是否会覆盖二进制文件或软件源配置。

以下是各方案的命令示例。确认后只运行选定的一组，失败时不要自行切换安装方式。

#### macOS (Homebrew — 推荐)

```bash
brew tap hashicorp/tap
brew install hashicorp/tap/terraform
```

#### macOS (手动下载)

```bash
ARCH=$(uname -m)
case "$ARCH" in
    x86_64|amd64) ARCH="amd64" ;;
    arm64|aarch64) ARCH="arm64" ;;
esac
curl -fsSL "https://releases.hashicorp.com/terraform/1.14.6/terraform_1.14.6_darwin_${ARCH}.zip" -o /tmp/terraform.zip
mkdir -p ~/.local/bin
unzip -o /tmp/terraform.zip -d ~/.local/bin/
chmod +x ~/.local/bin/terraform
export PATH="$HOME/.local/bin:$PATH"
```

#### Linux (手动下载)

```bash
ARCH=$(uname -m)
case "$ARCH" in
    x86_64|amd64) ARCH="amd64" ;;
    arm64|aarch64) ARCH="arm64" ;;
esac
curl -fsSL "https://releases.hashicorp.com/terraform/1.14.6/terraform_1.14.6_linux_${ARCH}.zip" -o /tmp/terraform.zip
mkdir -p ~/.local/bin
unzip -o /tmp/terraform.zip -d ~/.local/bin/
chmod +x ~/.local/bin/terraform
export PATH="$HOME/.local/bin:$PATH"
```

#### Linux (APT — Debian/Ubuntu)

```bash
sudo apt-get update && sudo apt-get install -y gnupg software-properties-common
wget -O- https://apt.releases.hashicorp.com/gpg | \
  gpg --dearmor | sudo tee /usr/share/keyrings/hashicorp-archive-keyring.gpg > /dev/null
echo "deb [signed-by=/usr/share/keyrings/hashicorp-archive-keyring.gpg] \
  https://apt.releases.hashicorp.com $(lsb_release -cs) main" | \
  sudo tee /etc/apt/sources.list.d/hashicorp.list
sudo apt-get update && sudo apt-get install terraform
```

#### Linux (YUM — RHEL/CentOS/Fedora)

```bash
sudo yum install -y yum-utils
sudo yum-config-manager --add-repo https://rpm.releases.hashicorp.com/RHEL/hashicorp.repo
sudo yum -y install terraform
```

安装后验证：

```bash
terraform version
```

### 第 3 步：初始化 Terraform 工作区

先确认目标目录包含 `.tf` 文件。展示工作目录、将使用的 Backend 和命令，说明会下载依赖、写入 `.terraform/`，并可能创建或更新 `.terraform.lock.hcl`。仅在用户确认初始化该目录后执行以下命令。

```bash
terraform init
```

`terraform init` 会执行：

1. **初始化 Backend** — 配置状态存储（默认为本地）
2. **安装 Provider 插件** — 下载 `.tf` 中声明的 Provider
3. **下载模块** — 获取引用的远程模块
4. **创建锁文件** — 生成 `.terraform.lock.hcl` 锁定版本

以下选项会改变初始化行为。只预览需要的选项，说明升级、重新配置或状态迁移的影响，确认后再执行。不要依次运行这些示例。

```bash
# 升级 Provider 和模块到约束范围内的最新版本
terraform init -upgrade

# 重新配置 Backend
terraform init -reconfigure

# 迁移 State 到新 Backend
terraform init -migrate-state
```

### 第 4 步：验证安装与初始化

```bash
# 检查版本
terraform version

# 检查配置文件语法（需要先 init）
terraform validate

# 格式化代码
terraform fmt -check
```

验证结果判断：

| 输出 | 含义 | 建议方案（变更前须确认） |
|------|------|----------|
| `Terraform vX.Y.Z` | 版本正常 | 安装成功 |
| `Success! The configuration is valid.` | validate 通过 | 初始化完成 |
| `Error: Failed to query available provider packages` | Provider 下载失败 | 检查网络或配置镜像 |
| `Error: Inconsistent dependency lock file` | 锁文件不一致 | 执行 `terraform init -upgrade` |
| `Error: Module not installed` | 模块未下载 | 执行 `terraform init` |
| `Error: No valid credential sources found` | Provider 凭证缺失 | 参考 **terraform-skill** 配置凭证 |

## 可选的安装脚本

`python scripts/setup_terraform.py` 不带 `--skip-install` 时可能直接安装。macOS 上脚本会先尝试 Homebrew，不可用或安装失败时会改用 ZIP 安装到 `~/.local/bin`。Linux 上使用 ZIP。只有用户确认了脚本的安装路径和可能的回退方案后才运行它。若用户只同意一种方式，使用第 2 步对应的命令。

## Terraform 中国镜像配置

Provider 下载失败时，先检查网络并询问用户是否要使用镜像，由用户选择可信的镜像源。不要自动切换下载源。

1. 确认生效的 CLI 配置路径。macOS/Linux 默认使用 `~/.terraformrc`，若设置了 `TF_CLI_CONFIG_FILE`，以该变量指定的文件为准。
2. 预览目标路径和最小变更，隐藏凭证。若已有 `provider_installation`，在原块内合并所选配置，保留其他规则。不要覆盖整个文件或直接追加重复块。
3. 用户确认后再写入。需要重试 `terraform init` 时，将重试命令和工作目录一并列入确认范围，或按第 3 步另行确认。

以下是新配置示例，按用户选择使用其中一个。

```hcl
# 阿里云镜像
provider_installation {
  network_mirror {
    url = "https://mirrors.aliyun.com/terraform/"
  }
}
```

或腾讯云镜像：

```hcl
provider_installation {
  network_mirror {
    url = "https://mirrors.tencent.com/terraform/"
  }
}
```

## 常见问题快速修复

| 问题 | 建议方案（变更前须确认） |
|------|---------|
| `command not found: terraform` | `brew install hashicorp/tap/terraform` 或参照安装流程 |
| `Error: Failed to query available provider packages` | 检查网络连接，或配置 Terraform Registry 镜像 |
| `Error: Backend initialization required` | 执行 `terraform init` |
| `Error: Plugin reinitialization required` | 执行 `terraform init -upgrade` |
| `Error: Inconsistent dependency lock file` | 执行 `terraform init -upgrade` 更新锁文件 |
| `Error: state snapshot was created by Terraform vX.Y.Z` | 升级 Terraform 版本 |
| `Error: Module not installed` | 执行 `terraform init` 或 `terraform get` |
| Provider 下载超时 | 配置 Terraform Registry 镜像（见上方） |
| `Error: No valid credential sources found` | 此为 Provider 凭证问题，参考 **terraform-skill** |

## 配置文件位置

| 文件 | 位置 | 说明 |
|------|------|------|
| CLI 配置 | `~/.terraformrc`（macOS/Linux） | 全局 CLI 配置（镜像等） |
| Provider 缓存 | `~/.terraform.d/plugins/` | 下载的 Provider 插件缓存 |
| 工作区 Provider | `.terraform/providers/` | 当前工作区的 Provider 插件 |
| 锁文件 | `.terraform.lock.hcl` | Provider 版本锁定（应提交到 Git） |
| State 文件 | `terraform.tfstate` | 本地状态文件（不应提交到 Git） |

## 与其他技能的关系

| 技能 | 职责 |
|------|------|
| **terraform-cli-setup**（本技能） | Terraform CLI 的安装、init、镜像配置等基础环境 |
| **terraform-skill** | Terraform 实际使用：编写配置、Provider 凭证配置、模块开发、测试、CI/CD |

> **关于阿里云 ROS**：阿里云资源编排服务（ROS）没有独立 CLI 工具，直接通过 `aliyun ros <API>` 使用 aliyun-cli 调用。如需使用 ROS，请确保 aliyun-cli 已安装（参考 **alicloud_cli** 技能）。

## 参考

- [Terraform CLI 配置文件](https://developer.hashicorp.com/terraform/cli/config/config-file)
- [terraform init 命令](https://developer.hashicorp.com/terraform/cli/commands/init)
- Terraform 官方文档：https://developer.hashicorp.com/terraform
- Terraform CLI 教程：https://developer.hashicorp.com/terraform/tutorials/cli
- Terraform 安装指南：https://developer.hashicorp.com/terraform/install
- Provider Registry：https://registry.terraform.io/
- GitHub 仓库：https://github.com/hashicorp/terraform
