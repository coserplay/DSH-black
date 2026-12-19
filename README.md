# DSH black

DSH black 是 DeepSeek Harness 手机版的工程实现（公开仓库，软件名 **DSH black**）。
需求与验收标准见 [`REQUIREMENTS.md`](./REQUIREMENTS.md)（A1–A47、S1–S18）。

## 构建与验证（全部在 GitHub Actions 完成）

- 本地禁止构建 APK；Android 产物只由 GitHub Actions 编译（JDK 17 + Android SDK + Gradle）。
- S1–S9 纯 Python 切片由 `.github/workflows/ci-python.yml` 在 Actions 中逐切片运行 `scripts/verify_*.sh`，产出 `VERIFY-S*.txt`。
- Android 端由 `.github/workflows/ci-android.yml` 编译 Debug APK，上传 artifact，并在 `main` 分支通过后推送到 `dist` 分支（`latest.json` + APK），不使用 GitHub Release。
- 所有产物和结论以 Actions 的实际日志为准。

## 目录

| 切片 | 目录 | 验收 |
|---|---|---|
| S1 全文检索 | `searchcore/` | A40 |
| S2 记忆持久化 | `memcore/` | A29 |
| S3 会话上下文与模型切换 | `ctxcore/` | A30 A31 |
| S4 计划执行 | `plancore/` | A32 |
| S5 防幻觉与需求对齐 | `guardcore/` | A33 A34 |
| S6 直答与输出完整性 | `answercore/` | A35 A36 |
| S7 云信任 | `cloudcore/` | A37 |
| S8 压缩与召回 | `compactcore/` | A38 A39 |
| S9 运行时持久与恢复 | `statecore/` | A10 |
| S10–S18 Android 端 | `android/` | A1–A28 A41–A47 |

## 边界

按 `REQUIREMENTS.md` §3 的不可承诺边界：真机硬件、GMS 服务端行为、内核反作弊、真实 3A 性能等不在本仓库能够保证的范围内；未在真机验证的项目不会标为已通过。App 内的 root/Linux 能力全部运行在 App 沙箱内，不 Root 真机。
