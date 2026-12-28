# LSPosedModuleCI

LSPosed 模块的兼容性验收工作流。业务仓库持有触发器、应用规则、受信签名、历史样本和凭据。框架仓库只运行自己的测试。模块签名、发布和人工合并由业务仓库负责。

## 执行顺序

1. 下载宿主，实测包名、签名、版本、ABI 及有序 APK 摘要。
2. JVM 检查候选及历史版本。检查器不依赖 Android 设备、模块包或测试包。
3. 仅在受信的默认分支定时任务中查询历史验收。输入身份与验收证据匹配时跳过模块构建和 ReDroid。手动、指定包、指定构建和断点重放均须重新验证。
4. 按需构建或核验指定模块。ARM64 作业在一次性 ReDroid 上检查开关两态、LSPosed 作用域和已安装的文件摘要。判定作业核对候选、模块和观测。
5. 只读作业可提出登记变更。业务仓库单独调用写入工作流，校验本轮来源、路径、摘要及远端分支头。分支前进时暂缓写入。

## 接入

在业务仓库的工作流中按完整提交 SHA 引用 [compatibility.yml](.github/workflows/compatibility.yml)。被调用工作流使用 [GitHub 工作流身份](https://docs.github.com/en/actions/reference/workflows-and-actions/contexts#job-context) 取回同一提交的框架工具。调用者保留本仓的定时与手动入口，显式传递允许的输入和单个探针目标。不要把整个凭据环境传给检查器。

- `verify` 为只读复验。执行权限为 `contents: read`、`actions: read`。
- `track` 为自动发现、复用及记录。需要持久化时，使用同一 SHA 的 [register.yml](.github/workflows/register.yml)，仅给写入作业 `contents: write`。
- `adapt` 向调用者返回确证的不兼容和适配资格。模型运行、凭据刷新、业务补丁核对和草稿 PR 由调用者的受信作业衔接。只在各自仓库配置托管账号。普通检查不需要模型或登录。框架提供模型与 CLI 默认值、补丁路径约束、候选身份、会话断点和加密诊断工具。

每个应用提供 `ci/apps/<app_id>.json` 和 `ci.adapter.APPS[app_id]`。配置和操作的输入、输出由 [协议](module_ci/contract.schema.json) 定义。入口可以使用 `module_ci.contract.serve` 处理独立的请求响应文件。工作流直接调用同一套校验器和处理函数。接口通过相对路径和 SHA-256 传递工件，不接受动态命令或任意脚本路径。

| 处理函数 | 业务职责 |
| --- | --- |
| `resolve` | 按渠道策略发现并下载候选，`sourcePolicy` 指向包含有序 `apks` 文件引用的清单 |
| `check` | 检查宿主与分组回归，交付检查报告和执行身份 |
| `lookup` | 复核原生历史表和归档，返回命中证明 |
| `build` | 按检查报告准备模块、测试 APK 和设备工具 |
| `open_device`、`probe` | 建立应用会话，控制开关，记录原生和启用后的观测 |
| `judge` | 区分通过、确证不兼容、业务失败和环境不可用 |
| `record` | 在副本内生成变更提案，保持历史格式 |

`validation_inputs` 给出业务源码、规则、构建配置、样本和模式身份。框架将当前工具 SHA、实测包和检查结果一并纳入复用条件。`runtime_files`、`report_files`、`evidence_files` 指定阶段间允许传递的文件，`restore` 恢复不宜上传的本地输入。`metadata` 和 `outcome` 提供原有徽章与下游工作流需要的字段。断点和独立复验使用 `replay` 重放固定输入。

## 本地检查

Python 3.11 以上、jsonschema 4.10 以上、PyYAML 以及 age。运行 `python3 -m unittest discover -v` 和 `actionlint`。设备验收另需支持 Binder 的原生 ARM64 Linux、Docker、ADB、7-Zip 和业务测试所需的依赖。

## 许可与来源

本仓库按 [GPL-3.0](LICENSE) 分发。DexKit 构建准备、下载与分包校验、ReDroid 引导、UI 工具、加密断点、运行记录校验及相关测试来自 [NKU100/ImPad](https://github.com/NKU100/ImPad/tree/ffd7915a1b0e535dc6131a12f4a659c6f3161012)，并作了适配。外部依赖保留原项目许可。此仓库不分发宿主应用、框架镜像、Magisk、Zygisk Next、LSPosed 或 DexKit 二进制文件。来源和摘要见 [ReDroid 环境](module_ci/redroid.py) 与 [DexKit 锁文件](gradle/dexkit-lock.json)。
