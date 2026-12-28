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
| `planRepair` | 复核失败证明、验收历史和业务限制，返回是否允许适配以及本轮上下文 |
| `reviewPatch` | 校验修复前后的宿主身份、实际差异及新检查报告，返回专项检查结论 |

`validation_inputs` 给出业务源码、规则、构建配置、样本和模式身份。框架将当前工具 SHA、实测包和检查结果一并纳入复用条件。`runtime_files`、`report_files`、`evidence_files` 指定阶段间允许传递的文件，`restore` 恢复不宜上传的本地输入。`metadata` 和 `outcome` 提供原有徽章与下游工作流需要的字段。断点和独立复验使用 `replay` 重放固定输入。

## 自动适配接口

调用方只在受信的 `adapt` 任务中使用修复工具。检查阶段返回 `eligible=true` 时，仓库自行核对候选规则和未完成任务。首次适配无需预先创建 Issue。恢复任务时沿用已核对的应用、APK 集和断点。

- `module_ci.managed` 的 `version` 输出固定 CLI 版本。`restore`、`persist` 和 `remove` 分步处理当前仓库的登录文件。仅在 `codex-managed-auth` 环境中恢复认证和写回刷新结果，写回步骤单独持有本仓库的令牌。
- `module_ci.codex_goal` 管理受限模型进程、认证检查、会话恢复、逐轮断点和复验失败后的继续处理。`MODULE_CI_MODEL`、`MODULE_CI_EFFORT` 可覆盖默认值。业务仓库的 `ci.repair` 实现 `DeviceRelay`、`runtime_tools`、`runtime_objective` 和 `verify`，限定设备操作、业务目标与补丁验收。
- `planRepair` 仅在受信 `adapt` 得到新的不兼容证据且历史检查符合策略时执行。已登记的候选可由业务层直接拦截。只有 `eligible=true` 的调用才会返回 `repair_sha`。从 `result_artifact` 对应的产物读取 `repair/`，由控制器保留原始内容。断点恢复也要再次检查本轮候选。
- 调用者在修复后的静态回归和构建通过后运行 `python3 -m module_ci.review --checkout <受信源码> --plan <repair 目录> --patch <差异> --report <新报告>`。保留原始 GitHub 运行身份，设置 `APP_ID`、`FRAMEWORK_SHA`、`OPERATION=adapt` 和 `REPAIR_SHA`。框架在临时索引重建提交树，校验路径、类型和业务报告，输出 `reviewed_tree`。发布时必须把该值传给 `publish_draft` 的 `expected_tree` 参数。
- `module_ci.publication.Tracking` 按本仓标签和候选身份识别原有任务。业务仓库生成说明、检查补丁并授权后，`recover_draft` 对照已登记的提交树恢复中断的发布，`publish_draft` 创建或更新草稿。只有业务仓库在独立作业复验同一提交、候选与模块通过后才能转为可审阅。
- 同一轮的独立复验使用带 `independent-` 前缀的输入和设备证据。准备和判定使用待验提交，设备控制程序来自触发工作流的受信提交。判断时核对工作流运行、应用、框架提交、源提交和工件摘要。设备准备失败时仅输出阶段、固定错误码以及业务方明确允许的诊断文件。

## 本地检查

Python 3.11 以上、jsonschema 4.10 以上、PyYAML 以及 age。运行 `python3 -m unittest discover -v` 和 `actionlint`。设备验收另需支持 Binder 的原生 ARM64 Linux、Docker、ADB、7-Zip 和业务测试所需的依赖。

## 许可与来源

本仓库按 [GPL-3.0](LICENSE) 分发。DexKit 构建准备、下载与分包校验、ReDroid 引导、UI 工具、加密断点、运行记录校验及相关测试来自 [NKU100/ImPad](https://github.com/NKU100/ImPad/tree/ffd7915a1b0e535dc6131a12f4a659c6f3161012)，并作了适配。外部依赖保留原项目许可。此仓库不分发宿主应用、框架镜像、Magisk、Zygisk Next、LSPosed 或 DexKit 二进制文件。来源和摘要见 [ReDroid 环境](module_ci/redroid.py) 与 [DexKit 锁文件](gradle/dexkit-lock.json)。
