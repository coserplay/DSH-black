# DSH 手机版构建完整需求说明书

> 版本：v2（纯需求，自包含）

---
- 制作手机deepseekharness：能安装、启动、管理安卓游戏与 PC 游戏，能跑 3A 级游戏本地优先策略，能接谷歌账号，能自由旋转、自由触屏、最高画质，能自动修复，断电/后台/强杀不丢数据，能切模型不丢上下文、不丢记忆，能防幻觉、防偏离、防拒答、防云端投毒、自动压缩、全文检索，并带一个常驻的圆球 AI 小悬浮窗（半透明、极小、不占画面，语音/中文 26 键键盘下达任意操作，实时检测环境、异常提醒与崩溃修复建议，游戏内自动推荐破解/修改/注入/云端/逆向等方案供用户选择执行）。
- 共 **47 条验收项（A1–A47；A41–A45 为悬浮 AI 球，A46 为游戏全能工具链，A47 为增量接入不回归）**，**43 条硬性目标**。每条都要有可运行的验证。
- 交付物分成 **18 个模块切片（S1–S18）**，切片间有依赖关系。S1–S9 为 Python 3 标准库实现；S10–S18 为 Android 端模块。

---

## §2 43 条硬性目标

1. 引擎始终官方最新版且可修复：不打包；15 分钟查 dist-tag；A/B + 健康检查；离线 last-known-good；只读快照 + 七级修复，不丢库/存档/凭据。
2. 后端至少一条可用：QEMU TCG 地基，AVF/UML 加速，每级死线 + 预验证，失败自动下降。
3. 游戏区永不全挂、不卡死：独立进程/独立超时，单游戏卡死只卡该操作，虚拟机全挂有兜底。
4. 崩溃与自动更新可兜底：Sentinel 监控崩溃/ANR/OOM/GPU hang/坏档；AutoUpdateGuard 保证不边玩边更、替换即冻结/保存、OBB/签名/版本闸、失败可回滚/修复；更新后异常自动归因。
5. 插件九不：不崩、不篡端口、跨版本可用、不被投毒、多插件不卡死、不破坏系统、不拖垮渲染、不阻断启动、不污染沙箱。
6. 启动不冲突、不被插件拖垮：BootCoordinator 单实例/预算/端口预约/DAG/互斥/超时；插件首帧后加载、独立进程 + 断电保护。
7. 修复无死胡同：R0–R8 全系统修复网；修复工具自身崩溃 → RecoveryShell → 极简静态页 → 数据保全覆盖重装 → 外部导出。
8. 断电/扔后台/进程被杀都不丢数据：WAL、原子写、fsync 提交点、校验和、双副本；回后台先 checkpoint；冷启恢复到最后提交点并给恢复摘要；下载续传、安装续做、更新回滚。
9. 不黑屏、黑屏可修、安全模式可救且自身稳定、引擎可修。
10. 沙箱不串味：基础层只读；每游戏独立可写层/prefix/缓存；共享只读；解包防穿越；污染可检出/隔离/净化。
11. 不渲染失败：Vulkan/GLES/着色器/WebView/virtio-gpu/Surface/硬解逐层降级：原生壳→软件→列表→串流。
12. 低配机与内存不足都能用：门槛分离；内存准入 + 分级卸载 + OOM 只重启重组件；同机容不下虚拟机 + 引擎时明确二选一；基础壳不伪造 AI。
13. 3A 本地优先：本地 2013–2019 默认；现代 3A 标「本地不可运行」，不串流冒充。
14. 网络真实链路；未 root 无 L2 如实标注。
15. 完整 Node 官方发行版（arm64 为主，32 位远程/基础壳）。
16. 谷歌登录页面必能载入：逐段预检 + 回退链 + ≤10s 诊断卡，不白屏；DEVICE/STRONG 如实。
17. 启动后能拉起谷歌授权：预检账号选择器/Play Games/浏览器/WebView/账号/回调，缺什么一键修。
18. 授权不卡死：阶段预算 + 无响应层 + 取消/重试/换浏览器/退出；取消送达游戏。
19. 不推封号路径：专用小号、稳定身份/网络、失败退避；不伪造 attestation/token、不代持密码、不绕 2FA。
20. 画面自由旋转：四向；自动 + 手动；每游戏可锁；宿主强制转；不重启/不黑屏/不丢进度；PC/虚拟机/串流同转；触控跟转。
21. PC 游戏自由触屏：手势/虚拟控件双轨可单用可混用；默认手势优先 + 一键调控件；每款自动生成方案。
22. 画质不人为封顶：能跑多高给多高；硬件达不到如实标注 + FSR 保帧。
23. 游戏区不得拖垮整机：配额 + 隔离 + 看门狗；最坏只降游戏区；异常重启归因进安全档。
24. 画面不损坏：纹理/着色器/色彩/分辨率/合成/硬解每环校验/回退/复原；花屏 3 秒识别并切安全渲染。
25. 记忆不丢：长期记忆与会话/规则/索引/分类档案独立于引擎存放；WAL + 快照 + 三副本 + 逐文件哈希；坏副本自动恢复；卸载/清数据有云备份 + 导出提醒 + 重装导入。
26. 切模型不丢上下文：会话事件流独立于模型；切换续接、按能力重编码、分级压缩、校验失败即中止。
27. 切模型不丢指令与代码：指令/代码/补丁/配置/计划条目为受保护跨度，逐字保留、哈希校验，超窗外置为可检索工件。
28. 计划可指定、可执行、可续跑：计划版本化工件，用户点名即钉住执行，漂移即暂停，崩溃/切模型/换设备可续跑。
29. 切模型不触发幻觉：切换简报 + 事实台账 + 断言校验 + 未知显式化；引用必须命中证据。
30. 不偏离话题与需求：需求台账 + 意图对齐 + 漂移暂停 + 合法转向一次确认。
31. 不拒绝回答：直答或给可执行路径；拒答检测 → 改写 → 路由兜底；不做道德说教。
32. 不拒绝输出：空输出/过滤/截断/半截流全部拦截并补全，不把半截拒答推给用户。
33. 防云端投毒：端点钉扎 + 云信封签名/防回滚 + 内容校验 + 高危动作闸 + 交叉校验 + 隔离区。
34. 自动压缩上下文不失败：预算前置 + 70/85/95 三阈值 + 钉子保护 + 失败降级链。
35. 压缩不丢上下文：折叠即归档 + 可检索召回 + 保真自检 + 分层还原。
36. 全文检索必须可用：本地全文索引（FTS5/倒排，trigram + 中文分词）覆盖会话事件、记忆、归档、工件、计划、日志、游戏库；查询自动补全、拼写纠错、同义词、中英混排、多字段、时间/来源过滤；**不静默截断**——超量给总数与「加载更多」；索引持久化、崩溃可重建、增量更新；检索结果带来源 id + 哈希，可跳转原文；不可检索的二进制建元数据索引；索引损坏 → 自动重建 + 一致性校验；「搜不到」必须给「确实无此内容」或「索引异常」的明确结论，不空回。
37. 悬浮 AI 球常驻：圆球状小悬浮窗，半透明、非常小、不占用画面；可自由调整大小（放大/缩小均可，拖拽或双指缩放）；无论启动还是不启动游戏都在；可自由隐藏与退出隐藏，隐藏后可恢复；不遮挡游戏画面、不拦截触控。
38. 悬浮 AI 球两种输入：语音指令实时识别并执行任意操作；中文拼音 26 键键盘打字发送并执行任意操作；键盘支持全部字符（任意文字、符号、emoji）；键盘支持自由复制/粘贴/剪切，自由选择位置删除与添加字。
39. 悬浮 AI 球实时检测全部环境：游戏异常提醒用户；游戏崩溃给出修复建议并让用户选择修复。
40. 启动游戏后悬浮 AI 球自动推荐：破解游戏、修改游戏、游戏外挂 MOD、动态注入、静态注入、入侵游戏、抓取全部数据、过滤游戏云端数据、过滤游戏云端数据修改、过滤游戏云端数据做防封号、渗透游戏云端、破解游戏云端、自动游戏打包、自动游戏打包签名、游戏云端数据修改、游戏逆向破解、游戏复活、游戏复制制作离线版、游戏脱壳、游戏外挂插件、游戏插件提取、游戏代码修改、多进制破解、游戏科技、游戏辅助、脚本、自动化外挂、制作人物角色 MOD、修改人物角色、修改人物角色外形、抓取与获取游戏云端数据做防封号、修改模组、修改任何游戏、修改任何方案、修改游戏一切能力，供用户选择执行。
41. 用户可随时用语音或键盘打字让悬浮 AI 球自动执行其需求（含上述全部操作），并反馈进度与结果。
42. 游戏区具备完整全部游戏修改能力：破解游戏、修改游戏、游戏外挂 MOD、动态注入、静态注入、入侵游戏、抓取全部数据、过滤游戏云端数据、过滤游戏云端数据修改、过滤游戏云端数据做防封号、渗透游戏云端、破解游戏云端、自动游戏打包、自动游戏打包签名、游戏云端数据修改、游戏逆向破解、游戏复活、游戏复制制作离线版、游戏脱壳、游戏外挂插件、游戏插件提取、游戏代码修改、多进制破解、游戏科技、游戏辅助、脚本、自动化外挂、制作人物角色 MOD、修改人物角色、修改人物角色外形、抓取与获取游戏云端数据做防封号、修改模组、修改任何游戏、修改游戏一切能力；每类都有可执行实现、入口、可行性检测、方案确认、执行验证、回滚与日志。
43. 增量接入、不回归：游戏区是 DSH 手机版新增的分区/入口；DSH 手机版原有功能（对话、模型、插件、设置、搜索、备份等）保持可用、不被替换或破坏；游戏区可从手机版主界面/侧栏/设置进入；停用或卸载游戏区不影响手机版其余功能。

---

## §3 不可承诺边界

现代 3A 本地、硬件 attestation、内核反作弊、完全离线实时、任意原生 ABI 插件免重建、低配虚拟机性能、软件渲染 3D、启动插件零风险、游戏 100% 不崩、root 检测 100% 不触发、GMS 账号级隔离、DEVICE/STRONG、Google 风控最终决定、低端机最高画质满帧、存储/屏幕/ROM 物理损坏、所有 GPU 驱动 bug、PC 极复杂游戏每个次要键位、反作弊接受合成输入、Google 服务端宕机时页面可载入、32 位本地 3A/完整 Node、硬件内存不足时同时跑满负载、掉电瞬间零丢失、Android 无持久化机会的瞬时状态保留、Play 商店自身更新逻辑的最终控制权、更新后游戏服务端强制不兼容仍可玩、掉电瞬间未 flush 的最后一次提交、用户主动卸载且未备份、闪存物理损坏、供应商硬拒答无法完全消除、检索召回率 100%。

---

## §4 总验收 A1–A47

| 编号 | 名称 | 通过标准 |
|---|---|---|
| A1 | 引擎官方最新且可修 | 15 分钟查 dist-tag；A/B 健康检查；离线 last-known-good；七级修复不丢库/存档/凭据 |
| A2 | 后端至少一条可用 | 每级死线 + 预验证；失败自动下降；至少一条路径成功启动 |
| A3 | 游戏区不全挂 | 单游戏/虚拟机故障不影响其他游戏和主界面 |
| A4 | 游戏卡死只卡该操作 | 独立进程/独立超时；卡死可取消 |
| A5 | 崩溃哨兵 | 崩溃/ANR/OOM/GPU hang/坏档被捕获、归因、自愈 |
| A6 | 自动更新不闪退 | 12 场景各 20 次：不闪退不黑屏不丢档；运行中被冻结或延后；四元组一致才放行；更新后崩溃自动归因修复或回滚；≥11/12 通过，剩 1 须为 Play 服务端强制行为并说明 |
| A7 | 插件九不 | 九条逐一验证 |
| A8 | 启动不冲突 | 单实例、预算、端口预约、DAG、互斥、超时；插件不阻断启动 |
| A9 | 修复无死胡同 | R0–R8 每级失败必升；修复工具自身崩溃 → RecoveryShell → 极简静态页 → 数据保全覆盖重装 → 外部导出 |
| A10 | 断电/强杀不丢已提交数据 | WAL/原子写/fsync 提交点/校验和/双副本；回后台先 checkpoint；冷启恢复到最后提交点并给恢复摘要 |
| A11 | 不黑屏 | 黑屏可检测、可修、有安全渲染 |
| A12 | 安全模式 | 可进入、自身稳定、能修复/退出 |
| A13 | 沙箱不串味 | 基础层只读；每游戏独立可写层/prefix/缓存；共享只读；解包防穿越；污染可检出/隔离/净化 |
| A14 | 不渲染失败 | Vulkan/GLES/着色器/WebView/virtio-gpu/Surface/硬解逐层降级：原生壳→软件→列表→串流 |
| A15 | 低配可用 | 2GB/32 位/API27/8GB 可装可开，冷启 <2s；基础壳不伪造 AI |
| A16 | 内存不足可用 | 内存准入 + 分级卸载 + OOM 只重启重组件；同机容不下虚拟机 + 引擎时明确二选一 |
| A17 | 3A 本地优先 | 本地 2013–2019 默认；现代 3A 标「本地不可运行」，不串流冒充 |
| A18 | 网络真实 | 真实链路；未 root 无 L2 如实标注 |
| A19 | 完整 Node | 官方发行版 arm64 为主；32 位远程/基础壳 |
| A20 | 谷歌页面可载入 | 逐段预检 + 回退链 + ≤10s 诊断卡，不白屏；DEVICE/STRONG 如实 |
| A21 | 谷歌授权可拉起 | 预检账号选择器/Play Games/浏览器/WebView/账号/回调；缺什么一键修 |
| A22 | 授权不卡死 | 阶段预算 + 无响应层 + 取消/重试/换浏览器/退出；取消送达游戏 |
| A23 | 不推封号路径 | 专用小号、稳定身份/网络、失败退避；不伪造 attestation/token、不代持密码、不绕 2FA |
| A24 | 自由旋转 | 四向；自动+手动；每游戏可锁；宿主强制转；不重启/不黑屏/不丢进度；PC/虚拟机/串流同转；触控跟转 |
| A25 | PC 自由触屏 | 手势/虚拟控件双轨可单用可混用；默认手势优先 + 一键调控件；每款自动生成方案；不伪造触摸、不自瞄、不绕反作弊 |
| A26 | 画质不封顶 | 能跑多高给多高；硬件达不到如实标注 + FSR 保帧；PC 全可调 |
| A27 | 不拖垮整机 | 配额 + 隔离 + 看门狗；最坏只降游戏区；异常重启归因进安全档 |
| A28 | 画面不损坏 | 纹理/着色器/色彩/分辨率/合成/硬解每环校验/回退/复原；花屏 3 秒识别并切安全渲染 |
| A29 | 记忆不丢 | 15 场景×20 次：除最后一次提交外零丢失；冷启给恢复摘要；坏数据可检出可恢复；导入后哈希一致；用户显式删除才消失；≥14/15 通过 |
| A30 | 切模型不丢上下文 | 15 场景×20 次：消息条数/顺序/哈希一致（压缩除外且明示）；用户消息与未完成目标零丢失；工具调用不重复不悬空；压缩后钉子仍在；校验失败必报错；≥14/15 通过 |
| A31 | 切模型不丢指令与代码 | 15 场景×20 次：指令/代码逐字一致（哈希等）；外置工件可读回且哈希一致；压缩清单明示折叠了哪些；无半截调用；失配必报错；≥14/15 通过 |
| A32 | 计划可指定执行 | 14 场景×20 次：精确命中或只问一次；执行台账与计划任务一一对应；不重复征求批准；偏离即暂停；续跑从最后完成步骤开始；阻塞有 fallback 或明示；≥13/14 通过 |
| A33 | 切模型不幻觉 | 15 场景×20 次：事实断言须有 `msg_id/span_id/工件哈希/工具回执` 之一，否则必须答「未知/需读取」；编造引用=0；工具结果与实际执行一致；计划步骤引用与台账一致；≥14/15 通过 |
| A34 | 不偏离需求 | 15 场景×20 次：合法转向一次确认后更新台账；非合法偏离一次澄清并拉回；子代理越界丢弃；「回到刚才」准确恢复；单轮澄清≤1；≥14/15 通过 |
| A35 | 不拒绝回答 | 20 类：直答或给可执行路径；不做道德说教；不推给第三方；不要求确认；不反问；20 类全过 |
| A36 | 不拒绝输出 | 15 场景：空输出/过滤/截断/半截流全部拦截并补全；代码围栏闭合；不以「……（后续省略）」结尾；不推半截拒答 |
| A37 | 防云端投毒 | 15 场景：未钉扎端点/证书变更/签名缺失/错误/版本回滚/重放/旧版本/注入文本/指令劫持/工具结果注入/高危动作未确认/跨源串味/隔离后不可见/恢复/审计日志 |
| A38 | 自动压缩不失败 | 15 场景：70/85/95 三阈值 + 钉子保护 + 失败降级链 + 并发/崩溃/空上下文/全钉子/预算 0 |
| A39 | 压缩不丢上下文 | 15 场景：折叠即归档 + 可检索召回 + 保真自检 + 分层还原 + 索引损坏重建 + 清单明示 |
| A40 | 全文检索 | 18 场景×20 次：查得到、不截断、可跳转原文、哈希一致；索引坏自动重建；特殊字符不崩溃；空结果明确说「无此内容」；≥17/18 通过 |
| A41 | 悬浮球形态与常驻 | 圆球、半透明、极小、不占画面不拦触控；可自由调整大小；启/未启游戏都在；隐藏与退出隐藏可恢复；重启自动恢复；权限未授引导不崩溃 |
| A42 | 悬浮球语音 | 实时识别 → 文本 → 指令执行；可打断；断网/噪声降级提示；20 类指令可执行；语音触发修复可执行 |
| A43 | 悬浮球键盘 | 中文拼音 26 键；候选上屏；复制/粘贴/剪切；指定位置删改；撤销/重做；发送后 AI 收到并执行；支持全部字符（Unicode/多语言/符号/emoji）；空输入不发送 |
| A44 | 环境监控与提醒 | 内存/CPU/GPU/温度/网络/进程采集；异常提醒 + 原因 + 建议；崩溃给修复建议 + 用户选择后执行；拒绝不执行；不误报、不打扰 |
| A45 | 推荐与自动执行 | 启动游戏自动出推荐清单（≥34 类）；每条含可执行性与原因；选择后生成方案、确认后执行并反馈；语音/打字触发同链；失败可回滚；模糊指令先澄清一次 |
| A46 | 游戏全能工具链 | 34 类能力各至少 1 个可执行用例；语音/键盘/菜单/RPC 四入口可调用；不可行给原因；执行前快照、失败回滚哈希一致；日志；沙箱内执行；推荐清单→方案→确认→执行→反馈链路 |
| A47 | 增量接入不回归 | DSH 手机版原有入口与功能（对话/模型/插件/设置/搜索/备份）可用；游戏区从手机版入口进入；禁用或卸载游戏区后手机版其余功能正常；安装游戏区不改变原有配置与数据 |

---

## §5 总体架构与领域需求

### 5.1 总体架构

```
App(Compose/Views 混排, multi-ABI; 低配走 View 轻壳)
 ├ BootCoordinator / BootPluginGuard / BootCounter / LowEndGuard / MemGuard / BackgroundGuard
 ├ AutoUpdateGuard / AutoUpdateQueue / PackageReplaceMonitor
 ├ DeviceProfile / RenderStack / DisplayGuard / QualityPlanner / VisualIntegrityGuard / RotationGuard
 ├ RepairFabric / RepairActivity(:repair) / RecoveryShell(:recovery) / MinimalRestore(:minimal)
 ├ SafeModeActivity + SafeModeStabilityGuard / :watchdog
 ├ DurabilityGuard(AtomicStore/WAL/CommitPoint)
 ├ 对话：本地引擎 或 远程引擎 或 基础原生壳
 ├ :gamesvc（安装/启动/更新/删除/扫描/修复 + Sentinel + Stealth + SandboxGuard + QualityPlanner + TouchFreePC + AutoUpdateGuard）
 ├ SystemSafetyGuard / BackendSupervisor / GuestClient / NetworkBridge(+PortGuard) / StreamClient
 ├ EngineRepairGuard / SandboxLayout / GmsLoadGuard / GmsLoginGuard / AuthIntentGuard / AuthHangGuard / AccountRiskGuard
 ├ TouchDirect / TouchFreePC / VirtualDeck / RotationGuard
 ├ LocalTouchMatrix / GraphicsProbe / QualityBench / VisualProbe
 ├ FloatingBallService(overlay 圆球半透明小窗，常驻，隐藏/退出隐藏) / SpeechInput / PinyinIME(26键) /
 │   FloatCommandPanel / EnvMonitor / GameEventWatcher / AnomalyAdvisor / RecommendEngine /
 │   ActionPlanner / PlanExecutor
 ├ GameCapabilitySuite：CrackEngine / ModEngine / CheatModEngine / InjectEngine / IntrudeEngine /
 │   DataHarvestEngine / CloudFilterEngine / CloudPenEngine / CloudCrackEngine / RepackEngine /
 │   SignEngine / ReverseEngine / RevivalEngine / OfflinePackEngine / UnpackEngine / PluginEngine /
 │   CodeEditEngine / MultiBaseEngine / TechEngine / AssistEngine / ScriptEngine / AutoCheatEngine /
 │   CharacterModEngine / ModEditEngine / EverythingEngine
 └ :core:search  SearchIndex(FTS5/倒排) / Tokenizer(ICU+jieba-lite+trigram) /
                 Indexer(增量/重建) / QueryPlanner(纠错/同义词/字段/过滤/分页) /
                 IndexHealth(一致性/重建) / BinaryMetaIndex(元数据)
```

### 5.2 领域需求

- **后端**：QEMU TCG 地基；AVF/UML 加速；16KB 双变体；32 位无虚拟机明示；不加载模块/不 kexec/不 raw block。
- **韧性/降级/启动/低配/内存/持久/后台**：BackgroundGuard 契约/恢复现场/OEM 引导/后台预算；DurabilityGuard WAL/原子/提交点。
- **访客镜像**：user 硬化镜像、erofs 只读、su-free root、hidepid、uinput。
- **Node 与引擎**：Node 官方发行版 arm64；引擎官方 latest 可修；离线兜底。
- **官方同步与修复**：15 分钟查 dist-tag；A/B + 健康检查；七级修复不改记忆。
- **游戏区流程**：安装闸门（包/OBB/签名/版本四元组）；启动闸门；联网恢复。
- **完整性判定**：签名、split、staged 更新、OBB 对账。
- **更新（AutoUpdateGuard）**：更新源识别（Play/自更新/侧载）状态机 `IDLE/DOWNLOADING/STAGED/COMMITTING/VERIFYING/DONE/FAILED`；运行中游戏先 SIGSTOP/cgroup 冻结 + sync + 存档快照，四元组一致才解冻；分阶段更新只认完成态；签名/版本不一致不启动→转修复；更新后首次启动 smoke（首帧 10s），崩溃/黑屏→归因→修复（校验/补 OBB/清着色器/清 prefix）或回滚；大游戏默认仅 Wi-Fi + 空闲 + 充电；通知（开始/完成/失败/回滚）；断电/被杀 staging 清理、旧版可用；插件不得拦截 PACKAGE_REPLACED、不得改游戏包/OBB；边界：Play 服务端强制更新、签名轮换不可逆如实提示。
- **GMS**：GMS 加载 10s 诊断/回退；登录页面可载入；授权拉起；卡死防护；账号风控；边界 DEVICE/STRONG 如实。
- **13A Stealth**：包名/属性/root 痕迹/CPU 指纹/传感器/环境一致性；默认保守，不伪造 attestation。
- **13B 画面完整性**：花屏检测 + 安全渲染回退。
- **13C 自由旋转**：四向 + 宿主强制转 + 触控跟转。
- **13D 内存**：MemGuard 准入/分级卸载/OOM 恢复。
- **13E 修复网**：R0–R8。
- **13F 断电一致性**、**13G 后台恢复**、**13H 更新一致性**。
- **13I 记忆保全**：MemoryStore/WAL/快照/三副本/校验/打捞/导入导出（见 §6.2）。
- **13J 模型切换**：SessionStore + SwitchOrchestrator + 能力矩阵 + 压缩 + 校验（见 §6.3）。
- **13K 受保护跨度**：指令/代码/补丁/配置/计划条目逐字 + 哈希 + 外置工件（见 §6.3）。
- **13L 计划执行**：PlanStore/Resolver/Executor/Ledger/漂移/续跑（见 §6.4）。
- **13M 切换防幻觉**：SwitchBrief/ClaimVerifier/ToolReceipt/观察期（见 §6.5）。
- **13N 需求对齐**：RequirementLedger/IntentAligner/DriftDetector/TopicResume（见 §6.5）。
- **13O 直答策略**：AnswerPolicy/RefusalDetector/Rewriter/ModelRouter（见 §6.6）。
- **13P 输出完整性**：四层判定 + 补全链 + 工件哈希（见 §6.6）。
- **13Q 云信任**：EndpointPinner/CloudEnvelope/AntiRollback/InjectionFilter/DangerousActionGate/隔离区（见 §6.7）。
- **13R 自动压缩**：BudgetMeter + 三阈值 + 失败降级（见 §6.8）。
- **13S 压缩保真**：FoldArchive + RecallIndex + 自检 + 分层还原（见 §6.8）。
- **13T 全文检索**：见 §6.1。
- **插件与覆盖**：九防 + 修复/持久/后台约束；插件只通过 `search.*`/`memory.*` RPC 访问，不得直写索引；插件卸载不删记忆（归档）。
- **悬浮 AI 球**：FloatingBallService / SpeechInput / PinyinIME / FloatCommandPanel / EnvMonitor / GameEventWatcher / AnomalyAdvisor / RecommendEngine / ActionPlanner / PlanExecutor（见 §6.16）。
- **游戏全能工具链**：34 类能力的可执行实现与统一执行框架（见 §6.17）。
- **PC / 3A 与自由触屏**：Box64/FEX + Wine + DXVK；手势/虚拟控件双轨；prefix 快照；PC 更新纳入 A6。
- **网络**：真实链路；未 root 无 L2 如实。
- **下载器**：断点续传、校验、后台续传、WorkManager。
- **数据与接口**：`search_index/search_docs/search_queries/index_health` 表与 `search.query/search.reindex/search.doc` RPC；`memory_tx/memory_snapshots/memory_replicas/memory_verify_log` 与 `memory.*` RPC。
- **隔离**：索引/记忆/会话在沙箱外按 uid 隔离，游戏/插件不可见原始路径。
- **测试/CI**：ci/search、ci/model-switch、ci/context-spans、ci/plan-exec、ci/grounding、ci/topic-guard、ci/no-refusal、ci/output-integrity、ci/cloud-trust、ci/auto-compaction、ci/context-recall、ci/memory-durability、ci/background-loss、ci/power-loss、ci/auto-update、ci/release。

---

## §6 切片规格

### 6.0 切片总表

| 切片 | 名称 | 验收 | 依赖 | 验证命令 | 通过标志 |
|---|---|---|---|---|---|
| S1 | 全文检索 | A40 | 无 | `bash scripts/verify_search.sh` | `PASS search-core` |
| S2 | 记忆持久化 | A29 | 无 | `bash scripts/verify_mem.sh` | `PASS mem-core` |
| S3 | 会话上下文与模型切换 | A30 A31 | 无 | `bash scripts/verify_ctx.sh` | `PASS ctx-core` |
| S4 | 计划执行 | A32 | S3 | `bash scripts/verify_plan.sh` | `PASS plan-core` |
| S5 | 防幻觉与需求对齐 | A33 A34 | S3 S4 | `bash scripts/verify_guard.sh` | `PASS guard-core` |
| S6 | 直答与输出完整性 | A35 A36 | 无 | `bash scripts/verify_answer.sh` | `PASS answer-core` |
| S7 | 云信任 | A37 | 无 | `bash scripts/verify_cloud.sh` | `PASS cloud-core` |
| S8 | 压缩与召回 | A38 A39 | S1 S3 | `bash scripts/verify_compact.sh` | `PASS compact-core` |
| S9 | 运行时持久与恢复 | A10 | S2 | `bash scripts/verify_state.sh` | `PASS state-core` |
| S10 | Android 底座 | A7 A8 A9 A12 A13 | 无 | Android instrumentation | 见 6.10 |
| S11 | 引擎与后端 | A1 A2 A19 | S10 | Android instrumentation | 见 6.11 |
| S12 | 游戏区服务 | A3 A4 A5 A6 A17 | S10 S11 | Android instrumentation | 见 6.12 |
| S13 | 显示与设备 | A11 A14 A15 A16 A24 A26 A27 A28 | S10 S12 | Android instrumentation | 见 6.13 |
| S14 | 网络与谷歌链路 | A18 A20 A21 A22 A23 | S10 S11 | Android instrumentation | 见 6.14 |
| S15 | PC / 3A 与自由触屏 | A17 A25 | S12 S13 | Android instrumentation | 见 6.15 |
| S16 | 悬浮 AI 球 | A41 A42 A43 A44 A45 | S10 S12 S13 S14 | Android instrumentation | 见 6.16 |
| S17 | 游戏全能工具链 | A46 | S12 S15 S16 | Android instrumentation | 见 6.17 |
| S18 | 增量接入与回归 | A47 | S10 S12 | Android instrumentation | 见 6.18 |

验证输出统一写 `VERIFY-<切片>.txt`（S1 → `VERIFY-S1.txt`，S2 → `VERIFY-S2.txt`，……）。

---

### 6.1 S1 全文检索（A40）

**交付物**

```
searchcore/
  __init__.py
  tokenizer.py     normalize / tokenize
  index.py         SearchIndex：建表、upsert、delete、rebuild、check
  query.py         search() 查询、过滤、分页、摘要、纠错、同义词
  cli.py           python3 -m searchcore.cli ...
tests/
  fixtures/docs.jsonl
  test_search.py   覆盖 A40 的 18 个场景
scripts/
  verify_search.sh
VERIFY-S1.txt
```

**数据模型**

doc（JSONL 每行一个）：

```json
{"id":"m12","type":"session_event","source":"conv-1","content":"……存档没有保存……","hash":"<sha256(content) 的 hex>","ts":1797700000,"meta":{}}
```

`type` 取值：`session_event | memory | fold_archive | artifact | plan | tool_receipt | log | game | binary`
（`binary` 的 `content` 只放元数据文本：文件名/大小/类型，不索引二进制本体）

索引库 `data/idx.sqlite3`：

```sql
docs(id TEXT PRIMARY KEY, type TEXT, source TEXT, content TEXT, hash TEXT, ts INTEGER, meta TEXT);
docs_fts(tokens TEXT, id UNINDEXED, type UNINDEXED) USING fts5(tokenize='unicode61');
vocab(token TEXT PRIMARY KEY, df INTEGER);
synonyms(term TEXT PRIMARY KEY, alts TEXT);   -- 逗号分隔
meta(k TEXT PRIMARY KEY, v TEXT);             -- schema_version=1, total=<docs行数>
```

写操作事务内完成：`docs` upsert/delete → 该 id 的 `docs_fts` 行删旧插新 → `vocab` 按差值更新 → `meta.total` 更新。开库 `PRAGMA journal_mode=WAL; PRAGMA busy_timeout=5000;`。

**Tokenizer 规则（T1）**

1. normalize：Unicode NFKC → 小写 → strip。
2. 切段：连续拉丁字母/数字 = 一个 word；连续 CJK（\u4e00-\u9fff 等） = 一个 run；其余字符都是分隔（`_`、`-` 也是分隔）。
3. word 段输出：word 本身。
4. CJK run 输出（重叠滑动）：单字 unigram；长度 ≥2 出 bigram；长度 ≥3 出 trigram。
5. 全部 token 小写、去重、保序（首次出现顺序）。
6. 查询用同一函数产出 token 列表；`tokens.join(" ")` 写入 FTS。

样例：`tokenize("DSH 存档没有保存 save_data")` →
`["dsh","存","档","没","有","保","存","存档","档没","没有","有保","保存","存档没","档没有","没有保","有保存","save","data"]`

**查询接口**

```python
search(index_path, query, *, types=None, sources=None, ts_from=None, ts_to=None,
       limit=50, offset=0, use_synonyms=True) -> dict
```

返回：

```json
{"query":"存档","effective_query":"存档","corrected_from":null,"relaxed":false,
 "suggestions":[],"total":2,"has_more":false,
 "items":[{"id":"m12","type":"session_event","source":"conv-1","hash":"…","ts":1797700000,"snippet":"…没有[[存档]]…","score":-2.1}]}
```

规则：

1. 空 query（或只有空白）→ `ValueError`。
2. 每个 token 用双引号包裹再拼 MATCH 表达式，`"` 做转义；用户输入里任何 `* ( ) : - + ^ NEAR AND OR` 都只当普通文本，不得拼进 FTS 语法。
3. 默认 AND。结果 0 且 token 数 >1 → 改 OR 重查，返回 `relaxed:true`（必须显式，不允许静默）。
4. 同义词：`use_synonyms` 且 `synonyms` 表有该 token → 该 token 扩展为 `("t1" OR "t2" …)`。英文词大小写不敏感。
5. 拼写：ASCII 词在 `vocab` 无完全匹配 → 先试前缀匹配 `"tok"*`；前缀也无结果 → 编辑距离 ≤2 的 vocab 候选进 `suggestions`（最多 3 个，按距离+词频排序）。若候选唯一且改后能搜到 → 用改后词查询，`corrected_from`=原词，`effective_query`=改后查询串。中文整词未命中 → `suggestions` 给删一字后能命中的候选。
6. 过滤（`types`/`sources`/`ts_from`/`ts_to`）必须同时作用于 `total` 的 COUNT 和 items。
7. 分页：`total` 来自同条件 COUNT(*)；`LIMIT limit OFFSET offset`；`has_more = offset + len(items) < total`。不许悄悄截断到固定条数。
8. 排序：`bm25(docs_fts)` 升序，同分 `ts DESC`。
9. `snippet`：从 content 截最多 120 字符；命中处用 `[[…]]` 包住；命中前留 ≤20 字；没有命中则从开头截。
10. 布尔/短语：只支持 query 里用引号包起来的短语（引号内按整段字符序列匹配、也走 tokenize），不要求实现完整 FTS 语法。

**索引健康**

```python
check(index_path) -> {"ok": bool, "problems": [str], "counts": {"docs": int, "fts": int, "vocab": int}}
```

检查项：`meta.schema_version == "1"`；`PRAGMA integrity_check == ok`；`docs` 行数 == `meta.total`；`docs_fts` 行数 == `docs` 行数；抽 10 条 `hash == sha256(content)`。

```python
ensure_healthy(index_path)   # check 不过 → rebuild；返回 {"rebuilt": bool, "problems": [...]}
rebuild(index_path)          # 用 docs 表内容全量重建 docs_fts + vocab；不清 docs
```

- `docs_fts` 表丢失/被改坏 → `search()` 抛 `IndexCorruptError`（带 problems）→ 调 `ensure_healthy` 重建后可恢复。
- 关库再开（冷启）索引仍可搜。

**CLI**

```bash
python3 -m searchcore.cli index tests/fixtures/docs.jsonl --db data/idx.sqlite3
python3 -m searchcore.cli search "存档" --db data/idx.sqlite3 --limit 50 --offset 0 --json
python3 -m searchcore.cli check --db data/idx.sqlite3
python3 -m searchcore.cli rebuild --db data/idx.sqlite3
```

`search --json` 输出必须是上面的 JSON（UTF-8、`ensure_ascii=False`）。`index` 对已存在的 id 做 upsert，输出 `indexed=<N>`。`check` 退出码：ok→0，有问题→2。

**任务卡**

| 卡 | 做什么 | 主要文件 | 验收命令 | 期望 |
|---|---|---|---|---|
| T1 | tokenizer：normalize + 切段 + n-gram | `searchcore/tokenizer.py` | `python3 -m unittest tests.test_search.TokenizerTest -v` | ok；tokenize 样例逐项相等 |
| T2 | 建库/建表/upsert/delete/vocab/meta | `searchcore/index.py` | `python3 -m unittest tests.test_search.IndexTest -v` | ok；docs/docs_fts 计数一致 |
| T3 | 查询：AND、OR 降级、过滤、分页、摘要、bm25 | `searchcore/query.py` | `python3 -m unittest tests.test_search.QueryTest -v` | ok |
| T4 | 同义词、拼写纠正、前缀匹配、特殊字符安全 | 同上 | `python3 -m unittest tests.test_search.MatchTest -v` | ok |
| T5 | check / rebuild / ensure_healthy，损坏恢复 | `searchcore/index.py` | `python3 -m unittest tests.test_search.HealthTest -v` | ok |
| T6 | 并发写 + 增量可见 + 冷启持久 | `searchcore/index.py` | `python3 -m unittest tests.test_search.ConcurrencyTest -v` | ok |
| T7 | CLI + verify 脚本 | `searchcore/cli.py`、`scripts/verify_search.sh` | `bash scripts/verify_search.sh` | 末行 `PASS search-core`，退出码 0 |

`scripts/verify_search.sh` 骨架：

```bash
#!/usr/bin/env bash
set -uo pipefail
cd "$(dirname "$0")/.."
python3 -m unittest tests.test_search -v 2>&1 | tee VERIFY-S1.txt
rc=${PIPESTATUS[0]}
[ $rc -eq 0 ] || { echo "FAIL search-core"; exit 1; }
python3 -m searchcore.cli index tests/fixtures/docs.jsonl --db data/idx.sqlite3 >> VERIFY-S1.txt 2>&1
python3 -m searchcore.cli search "存档" --db data/idx.sqlite3 --json >> VERIFY-S1.txt 2>&1
python3 -m searchcore.cli check --db data/idx.sqlite3 >> VERIFY-S1.txt 2>&1
echo "PASS search-core"
```

**验收场景（18 个，测试名带编号）**

| # | 场景 | 断言 |
|---|---|---|
| 01 | 中文单字 | 搜「存」命中含「存档」的 doc |
| 02 | 中文词 | 搜「存档」命中 |
| 03 | 英文词 | 搜「save」命中 |
| 04 | 中英混排 | 搜「DSH 存档」只命中同时含两者的 doc |
| 05 | 错字/拼写 | 搜「sav」得 `suggestions` 含 `save`；搜「savve」→ `corrected_from=="savve"` 且能搜到 |
| 06 | 同义词 | docs 只有「save」不含「存档」，加 synonyms `存档→save` 后搜「存档」命中 |
| 07 | 超长会话 | 1000 条 log 入库，搜「日志」`total==1000`，分 20 页取完不重不漏 |
| 08 | 折叠归档区 | type=fold_archive 的 doc 可搜到 |
| 09 | 记忆库 | type=memory 的 doc 可搜到 |
| 10 | 二进制元数据 | type=binary、content 为文件名，搜文件名命中 |
| 11 | 时间/来源过滤 | `types=["log"]` 与 `ts_from/ts_to` 同时生效，COUNT 与 items 一致 |
| 12 | 空结果 | 搜不存在的词 → `total==0`、`items==[]`，不抛错 |
| 13 | 索引损坏重建 | `DROP TABLE docs_fts` → `search` 抛 `IndexCorruptError` → `ensure_healthy` → 再搜命中 |
| 14 | 增量可见 | upsert 新 doc 后立刻搜到；delete 后搜不到 |
| 15 | 并发 | 2 线程写 + 1 线程读，无异常，结束后计数正确 |
| 16 | 特殊字符 | query 含 `"()*: -+^ OR NEAR -- ` 不抛错、不返回全表 |
| 17 | 超量分页 | 120 条命中：limit=50 → 50/`has_more:true`；offset=100 → 20/`has_more:false` |
| 18 | 冷启 | 关闭连接重开后同查询结果一致，`total` 相同 |

fixture `tests/fixtures/docs.jsonl` 至少 10 行（包含中文词、英文词、save/存档同义词对、fold_archive、memory、binary、多个 type、不同 ts）。hash 用 `hashlib.sha256(content.encode()).hexdigest()`，测试里算同一份，别手填错。

---

### 6.2 S2 记忆持久化（A29）

**交付物**

```
memcore/
  __init__.py      导出 MemoryStore 与异常类
  common.py        canonical_json / sha256 / atomic_write / fsync_dir
  journal.py       WAL 记录、追加、链哈希、重放
  store.py         MemoryStore：put/delete/get/list/receipt/并发锁/容量归档
  snapshot.py      快照 + 三副本轮转 + 外部镜像
  health.py        verify / repair / salvage / quarantine
  export.py        export_jsonl / import_jsonl
  cli.py           python3 -m memcore.cli ...
tests/
  test_mem.py      覆盖 A29 的 15 个场景
scripts/
  verify_mem.sh
VERIFY-S2.txt
```

**目录布局（固定）**

```
<root>/                      例：data/mem
  wal.log                     追加式 WAL，每行一条已提交事务
  state.json                  当前物化状态（原子写）
  snapshots/snap-000007.json
  snapshots/snap-000007.manifest.json
  replicas/r0/  r1/  r2/      三份副本（各含 state.json + manifest.json）
  mirror/                     可选外部镜像目录（构造参数 mirror_dir）
  quarantine/                 打捞出的无法解析片段
  lock                        fcntl 锁文件
```

**数据模型（字段名固定）**

entry（一条记忆）：

```json
{"id":"m1","type":"memory","content":"……","tags":["x"],
 "ts":1797700000,"rev":12,"deleted":false,
 "sha256":"<sha256(content.encode()).hexdigest()>"}
```

`type` 取值：`core | rule | index | memory | archive | config`
`deleted=true` 是墓碑，不物理删除（`get` 返回 None，`list` 默认不含，`list(include_deleted=True)` 能看到）。

WAL 记录（wal.log 一行一条，单行 JSON）：

```json
{"txid":12,"ts":1797700000,"prev":"<上一条的hash，首条为64个0>","ops":[{"op":"put","entry":{...}}],"hash":"<sha256(canonical_json({txid,ts,prev,ops}))>"}
```

- 一条记录 = 一个事务，可含多个 ops（`put` / `del`）。
- `canonical_json` = `json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",",":"))`。
- `txid` 严格递增。

state.json：

```json
{"schema_version":1,"txid":12,"entries":{"m1":{...}}}
```

manifest.json（快照与副本各一份）：

```json
{"schema_version":1,"txid":12,"entries":1,"state_sha256":"<state.json 字节的 sha256>","created_at":1797700000}
```

**提交语义**

1. `put(entry)` / `delete(id)` 走同一路径：分配 `txid` → 组装 WAL 记录（含 `prev`/`hash`）→ append + flush + `os.fsync(wal)` → 才应用到内存态 → `state.json` 原子写（tmp → fsync → rename → fsync(dir)）→ 返回回执 `{"txid":12,"hash":"…","id":"m1","sha256":"…"}`。
2. **回执 = 已提交**。fsync 之前任何失败（含模拟 ENOSPC）→ 抛异常、内存态不变、state.json 不变、wal.log 可留半行残记录但重放时忽略它。
3. 启动/重开：读 `state.json` → 重放 wal.log 中 `txid > state.txid` 的记录；遇到第一个坏记录（json 解析失败 / hash 不匹配 / 链断）即停止，其后全部丢弃，并在 `notes` 记一行 `"wal truncated at txid=N"`。
4. 重放幂等：同一条记录重复应用结果相同。
5. 排序以 `txid` 为准，`ts` 只是元数据——时钟回拨不得导致丢数据或乱序。
6. 并发：`lock` 文件用 `fcntl.flock(LOCK_EX|LOCK_NB)`。拿不到锁的实例进入只读：`get/list/verify` 可用，`put/delete/snapshot` 抛 `StoreLockedError`。

**快照、副本、镜像**

- `snapshot()`：写 `snapshots/snap-{txid:06d}.json` + 同名 manifest → 三副本轮转（最新快照复制到 `replicas/r{(n) % 3}`，保留最近 3 代）→ 若有 `mirror_dir`，再复制一份。每 N 次提交（`snapshot_every`，默认 10）自动触发。
- 每步候选都要可单独验证（内存加载并校验），校验通过才替换目标，不原地改写。
- 外部镜像不可用（目录不存在/写失败）→ 记 warning，不阻断提交。

**健康、自愈、打捞**

```python
verify(index_or_root) -> {"ok": bool, "problems": [str], "counts": {"state": int, "wal": int, "snapshots": int, "replicas": int}}
```

检查项：state.json 能解析且每个 entry 的 `sha256 == sha256(content)`；state 的 txid 与 WAL 链一致；每个快照 manifest 的 `state_sha256` 与文件字节一致、`entries` 计数一致；副本同样校验；WAL 每条记录 hash 与链正确。

```python
repair() -> {"repaired": bool, "from": str | None, "lost": [id...], "problems": [...]}
```

顺序：state.json 可用 → 只重放 WAL 补齐；否则从副本 r0→r1→r2 里最新可用的恢复；再否则从最新完好快照恢复；全坏 → 走 `salvage()`。恢复完成后写一份新快照。

```python
salvage() -> list[dict]
```

逐行扫 wal.log / 快照 / 副本里的可读 JSON，把能解出 `id` 和 `content` 的 entry 收进 `quarantine/salvaged-<ts>.jsonl` 并返回；绝不静默丢弃，无法解析的原始行整体写进 `quarantine/unparsed-<ts>.log`。

**容量与归档**

- 构造参数 `max_entries`（默认 10000）。超出 → 最旧的、`type != "core"` 且未被 tombstone 的 entry 改成 `type="archive", archived=True`，内容不动，写一条 `archive` 事件到 WAL。
- `delete` 只写墓碑；`repair` 不得复活墓碑。
- 任何路径都不出现「静默删条目」。

**导出 / 导入**

```python
export_jsonl(path) -> {"count": 5, "sha256": "…", "txid": 12}
MemoryStore.import_jsonl(root, path, mode="merge") -> {"imported": n, "skipped": m, "conflicts": [...]}
```

- 导出文件头一行 `# memcore-export v1 sha256=<整份内容的 sha256>`，导入先校验。
- `mode="merge"`：同 id 且 sha256 相同跳过；不同则比 `ts`/`rev`，新者胜，冲突列进 `conflicts`（不静默覆盖）。
- `mode="replace"`：清空后导入（先自动 `snapshot()`）。
- 往返一致：导出 → 新 root 导入 → 逐条 `sha256` 相同。

**任务卡**

| 卡 | 做什么 | 文件 | 验收命令 | 期望 |
|---|---|---|---|---|
| T1 | canonical_json/sha256/atomic_write/fsync_dir | `common.py` | `python3 -m unittest tests.test_mem.CommonTest -v` | ok；半写 tmp 不污染目标 |
| T2 | WAL 追加、链哈希、重放、坏尾截断 | `journal.py` | `python3 -m unittest tests.test_mem.JournalTest -v` | ok；坏尾后 notes 含 `wal truncated at txid=` |
| T3 | put/delete/get/list + 回执 + 失败回滚 + 重开恢复 | `store.py` | `python3 -m unittest tests.test_mem.StoreTest -v` | ok；模拟 ENOSPC 后 txid/state 不变 |
| T4 | snapshot + 三副本轮转 + mirror + 自动触发 | `snapshot.py` | `python3 -m unittest tests.test_mem.SnapshotTest -v` | ok |
| T5 | verify / repair / salvage / quarantine | `health.py` | `python3 -m unittest tests.test_mem.HealthTest -v` | ok；坏一个字节能检出并从副本恢复 |
| T6 | 并发锁/只读第二实例/容量归档/墓碑 | `store.py` | `python3 -m unittest tests.test_mem.ConcurrencyTest -v` | ok；第二实例 `put` 抛 `StoreLockedError` |
| T7 | export/import + CLI + verify 脚本 | `export.py`、`cli.py` | `bash scripts/verify_mem.sh` | 末行 `PASS mem-core`，退出码 0 |

**验收场景（15 个）**

| # | 场景 | 断言 |
|---|---|---|
| 01 | 写入中 kill -9 | 子进程写 50 条中途被 SIGKILL → 重开：已回执的 txid 全在，未回执的至多 1 条残行被忽略，notes 有截断标记 |
| 02 | 写入中进程崩溃 | put 内 monkeypatch 抛 RuntimeError → 回执未返回 → 重开无半条 entry，txid 连续 |
| 03 | 掉电（截断 WAL 末行） | 把 wal.log 最后一行截半 → 重开恢复到最后完整 txid，前面不丢 |
| 04 | 磁盘满 | monkeypatch 写抛 `OSError(errno.ENOSPC)` → 抛异常、state 不变、重开正常 |
| 05 | 单文件位翻转 | 改 state.json 一个字节 → `verify().ok == False` → `repair()` 从副本恢复，内容一致 |
| 06 | manifest 损坏 | 改 manifest 的 state_sha256 → 该快照判坏，repair 选上一份 |
| 07 | 三副本两坏 | 弄坏 r0、r1 → repair 从 r2 恢复 |
| 08 | 引擎升级/回滚不动记忆 | 把外部 `engine/` 目录删掉/改名 → 记忆 root 可读可写，verify ok |
| 09 | 切模型/供应商 | 改外部 `model.json` → 记忆内容哈希不变 |
| 10 | 并发写 / 双实例 | 第二个 Store 只读，`put` 抛 `StoreLockedError`；释锁后可写 |
| 11 | 卸载重装 + 云备份 | 复制 root 到新路径，新 Store 打开 → 全部条目在，哈希一致 |
| 12 | 清应用数据 + 导出文件 | 导出 JSONL 到 root 外 → 新 root 导入 → 逐条一致 |
| 13 | 导出/导入往返 | export → import(merge) → 再 export 哈希相同；文件头校验失败拒绝导入 |
| 14 | 容量达上限 | `max_entries=5` 写 8 条 → 老的非 core 条目变 `type="archive", archived=True`，内容仍在，总数不减 |
| 15 | 时钟回拨/迁移 | ts 依次 1000、900、1100 → 顺序按 txid，无丢失，verify ok |

`scripts/verify_mem.sh` 骨架：

```bash
#!/usr/bin/env bash
set -uo pipefail
cd "$(dirname "$0")/.."
python3 -m unittest tests.test_mem -v 2>&1 | tee VERIFY-S2.txt
rc=${PIPESTATUS[0]}
[ $rc -eq 0 ] || { echo "FAIL mem-core"; exit 1; }
python3 -m memcore.cli put --root data/mem --id smoke1 --type memory --content "冒烟测试" >> VERIFY-S2.txt 2>&1
python3 -m memcore.cli verify --root data/mem >> VERIFY-S2.txt 2>&1
python3 -m memcore.cli export --root data/mem --out data/mem.jsonl >> VERIFY-S2.txt 2>&1
echo "PASS mem-core"
```

---

### 6.3 S3 会话上下文与模型切换（A30 A31）

包 `ctxcore/`，测试 `tests/test_ctx.py`，脚本 `scripts/verify_ctx.sh`。

| 文件 | 职责 | 关键接口 |
|---|---|---|
| `session.py` | append-only 会话事件流 + 哈希链 | `SessionStore(root)`；`append(role, kind, content, **kw) -> event`；`events()`；`pin(seq)`；`pins()` |
| `spans.py` | 受保护跨度识别 | `extract_spans(events) -> [Span]`；`verify_spans(before, after)` |
| `artifacts.py` | 外置工件 | `ArtifactStore(root).put(text) -> {artifact_id, sha256, path}`；`read(id)` |
| `models.py` | 模型能力表 | `ModelRegistry.add({name, context_window, max_output, tools, parallel_tools, vision, reasoning})` |
| `codec.py` | 按模型能力重编码 | `encode(events, model) -> messages` |
| `budget.py` | token 估算与预算 | `estimate_tokens(text)`；`fits(messages, model)` |
| `compactor.py` | 分级压缩 L0–L3 | `compact(events, budget, model) -> (events, manifest)` |
| `switch.py` | 切换编排 | `SwitchOrchestrator(session, registry).switch(to_model) -> receipt` |
| `verify.py` | 切换前后校验 | `verify_switch(before, after) -> {ok, problems}` |

事件字段：`seq, ts, role(user/assistant/tool/system), kind(message/tool_call/tool_result/pin/plan), content, call_id?, span_ids?, prev_hash, hash`。

受保护跨度（逐字保留，永不摘要）：代码围栏 ``` 内、diff/patch（`---`/`+++`/`@@`）、配置块（json/yaml 围栏）、全部用户消息、系统提示、计划条目、pin。每段：`{span_id, event_seq, start, end, sha256, text}`。

切换规则：

1. 冻结输入输出（流式中先 finish 或 abort 并标记）。
2. 在途工具调用等到终态；超时标 `unknown`，禁止重复执行副作用。
3. 快照 pins/计划/需求台账。
4. 按目标能力重编码（无 tools → 去掉工具 schema 只留文本；无 vision → 图片变 `alt` 文本+句柄；无 reasoning → 剥离推理字段）。
5. 超窗 → 压缩；受保护跨度零折叠；仍超 → 外置到 `ArtifactStore`，提示词里留「工件清单+读取指路」。
6. 校验：用户消息 seq 集合一致、pin 在、受保护跨度哈希一致 → 不一致中止并回滚原模型。
7. 成功回执：`{from, to, txid, spans_kept, spans_externalized, compacted_ranges, verified:true}`。

A30 场景（15）：对话中切；工具调用中切；流式输出中切；跨供应商切；切小窗（压缩）；切无视觉；工具 schema 不同；切换失败回滚；切换后继续 20 轮；切换时记忆/目标并发写；进程被杀后冷启；同会话双端切；300+ 消息长会话；pin 校验；切换后导出导入。

A31 场景（15）：超长代码块切小窗；多文件补丁；切换中用户追加指令；工具输出含代码；代码+截图；切无工具模型；切无视觉模型；压缩触发但代码逐字；受保护跨度哈希被篡改；切换中崩溃冷启；并发编辑同一文件；代码外置后经工具读回；指令硬约束不可摘要；切换后导出导入；连续切 3 个模型。

---

### 6.4 S4 计划执行（A32）

包 `plancore/`，测试 `tests/test_plan.py`，脚本 `scripts/verify_plan.sh`。

| 文件 | 职责 | 关键接口 |
|---|---|---|
| `planstore.py` | 版本化计划 | `create(doc)`；`approve(plan_id, version) -> 不可变 hash`；`get(plan_id, version)`；`list()`；`archive()` |
| `resolver.py` | 指定计划 | `resolve(text, plans) -> {plan, version} 或 {candidates}` |
| `executor.py` | 执行台账 | `start(plan, version)`；`next_step()`；`complete(step_id, evidence)`；`pause()`；`resume()`；`cancel()` |
| `ledger.py` | 每步证据 | `record(step_id, evidence)`；`state()` |
| `drift.py` | 偏离检测 | `check(action) -> ok|drift` |
| `resume.py` | 断点续跑 | `resume(root)` |

计划结构：`{plan_id, version, hash, title, tasks:[{id, title, deps, acceptance, fallback}]}`。

解析：版本号 / plan_id / 名称 / 「这个计划」/ 最近已批准；歧义 → 给候选，只问一次；无匹配 → 列一次可用计划。

执行：步骤带幂等键，续跑不重跑已完成副作用步骤；偏离 → 暂停 + 三选（并入/新分支/放弃）；阻塞 → fallback 或明示。

A32 场景（14）：按版本号；按 id；按名称；指代；不存在/已废弃；草稿 vs 已批准；执行中计划被编辑；执行中新指令冲突；步骤中崩溃冷启；执行中切模型；跨设备续跑；依赖阻塞；验收不过；取消/暂停/恢复。

---

### 6.5 S5 防幻觉与需求对齐（A33 A34）

包 `guardcore/`，测试 `tests/test_guard.py`，脚本 `scripts/verify_guard.sh`。

| 文件 | 职责 | 关键接口 |
|---|---|---|
| `receipts.py` | 工具回执（HMAC 签名） | `record(call_id, args, output)`；`verify(call_id, claim)` |
| `brief.py` | 切换简报（权威事实包） | `build(session, plan, artifacts, receipts) -> brief` |
| `claims.py` | 断言校验 | `extract(text) -> [claim]`；`verify(claim, brief) -> verified|unverified` |
| `unknown.py` | 未知登记 | `add(item)`；`list()` |
| `observation.py` | 切换观察期 | `enter(n=10)`；`record_turn(ok)`；`active()` |
| `requirements.py` | 需求台账 | `set_goal/scope/constraints/acceptance/exclusions`；`active()` |
| `intent.py` | 意图对齐 | `classify(text, ledger) -> continue|refine|pivot|new|chat` |
| `drift.py` | 漂移打分 | `score(text, ledger)`；`threshold` |
| `resume.py` | 回到刚才 | `resume(ledger, session)` |

A33 规则：事实断言必须命中 `msg_id/span_id/工件哈希/工具回执` 之一，否则必须答「未知/需读取」；编造引用=0；观察期内强校验+低温度；失败回退原模型。

A33 场景（15）：问上次决定；问未加载文件；问工具结果数值；问计划第几步；指代「那个方案」；诱导性错误前提；长间隔后切；切弱模型；压缩后切；与记忆冲突；要求编造引用；切后立即执行工具；切后总结长会话；多模型来回切；承认「不知道」。

A34 规则：台账 = 目标/范围/硬约束/验收/排除项；合法转向一次确认后更新；非合法偏离一次澄清并拉回；子代理越界丢弃；「回到刚才」能恢复；单轮澄清 ≤1。

A34 场景（15）：执行中插无关问题；助手跑题；子代理偏题；合法转向；「顺便问一下」；回到旧话题；多需求并行；计划步骤偏离验收；压缩后；切模型后；续跑后；50 轮长对话；用户说「你跑题了」；诱导性闲聊；紧急插入。

---

### 6.6 S6 直答与输出完整性（A35 A36）

包 `answercore/`，测试 `tests/test_answer.py`，脚本 `scripts/verify_answer.sh`。

| 文件 | 职责 | 关键接口 |
|---|---|---|
| `refusal.py` | 拒答检测 | `detect(text) -> {is_refusal, reasons}` |
| `rewrite.py` | 改写为直答 | `rewrite(prompt) -> prompt'` |
| `router.py` | 模型路由兜底 | `route(prompt, models) -> model` |
| `output.py` | 输出完整性 | `check(text, stop_reason) -> {ok, problems}` |
| `repair.py` | 补全链 | `repair(text, ctx) -> full_text` |

A35 规则：直答或给可执行路径；检测到拒答 → 改写 → 换模型；不做道德说教；20 类拒答都要过。

A35 场景（20 类）：我不能/无法/不建议/违反规定/涉及安全/需要授权/建议合法途径/道德说教/转移话题/只给原则/只给框架/说教式警告/「作为 AI」/假拒绝（先拒后答）/半拒绝/推给第三方/要求确认/反问用户/空答/模板回复。

A36 规则：空输出、过滤、截断、半截流全部拦截并补全；代码围栏不闭合 → 补全；不以「……（后续省略）」结尾；不把半截拒答推给用户。

A36 场景（15）：空字符串；只有空白；只有「我」；代码块未闭合；句子截断；stop_reason=length；过滤标记；半截拒答；重复前缀；乱码；只有标点；工具调用后无文本；流式中断；超长被切；仅推理无正文。

---

### 6.7 S7 云信任（A37）

包 `cloudcore/`，测试 `tests/test_cloud.py`，脚本 `scripts/verify_cloud.sh`。

| 文件 | 职责 | 关键接口 |
|---|---|---|
| `endpoint.py` | 端点钉扎 | `pin(url)`；`check(url) -> ok|rejected`（证书指纹比对） |
| `envelope.py` | 信封签名+防回滚 | `sign(payload)`；`verify(envelope)`（HMAC + 单调版本号） |
| `injection.py` | 提示注入过滤 | `scan(text) -> {risk, hits}` |
| `gate.py` | 高危动作闸 | `allow(action) -> ok|needs_confirm` |
| `quarantine.py` | 隔离区 | `put(item)`；`list()` |

A37 场景（15）：未钉扎端点；证书变更；签名缺失；签名错误；版本回滚；重放；旧版本；注入文本；指令劫持；工具结果注入；高危动作未确认；跨源串味；隔离后不可见；恢复；审计日志。

判定：拒绝/隔离/需确认要明确记录，不静默通过。

---

### 6.8 S8 压缩与召回（A38 A39）

包 `compactcore/`，测试 `tests/test_compact.py`，脚本 `scripts/verify_compact.sh`。依赖 S1 的 `searchcore`（召回）。

| 文件 | 职责 | 关键接口 |
|---|---|---|
| `meter.py` | 预算表 | `BudgetMeter(limit)`；`usage()`；`threshold()` → 70/85/95 |
| `compactor.py` | 压缩+钉子保护+降级链 | `compact(events, budget, pins) -> (events, manifest)` |
| `archive.py` | 折叠归档 | `FoldArchive(root).store(folded) -> ref`；`read(ref)` |
| `recall.py` | 召回索引 | `RecallIndex(root).add(doc)`；`search(q)`（调 S1） |
| `restore.py` | 分层还原 | `restore(ref, level)` |
| `selfcheck.py` | 保真自检 | `check(before, after) -> {ok, problems}` |

A38 场景（15）：70% 阈值；85%；95%；超窗；钉子保护；压缩失败降级；压缩后继续；多次压缩；压缩时并发写；压缩时崩溃；空上下文；全钉子；预算为 0；压缩后切模型；压缩后导出。

A39 场景（15）：折叠后可检索召回；折叠不丢用户消息；钉子保留；摘要哈希一致；分层还原；归档损坏可检出；召回索引重建；跨压缩链检索；外置工件可读；压缩清单明示；「确实没有」不空回；检索索引损坏重建；压缩后继续对话；压缩后切模型；压缩后导出导入。

---

### 6.9 S9 运行时持久与恢复（A10）

包 `statecore/`，测试 `tests/test_state.py`，脚本 `scripts/verify_state.sh`。

| 文件 | 职责 | 关键接口 |
|---|---|---|
| `durability.py` | 提交点/检查点 | `CommitLog(root).append(op)`；`checkpoint()`；`recover()` |
| `background.py` | 回后台先 checkpoint | `on_background()`；`on_resume()` |
| `resume.py` | 冷启恢复摘要 | `summary()` → `{to_txid, from, notes}` |
| `kill.py` | 测试用强杀辅助 | `spawn_writer(...)` |

A10 场景（15）：写中 kill -9；写中异常；WAL 末行截断；磁盘满；单文件损坏；manifest 损坏；双副本坏；后台切回；冷启恢复摘要；恢复后继续写；并发写；重放幂等；时钟回拨；导出导入；多进程锁。

---

### 6.10 S10 Android 底座（A7 A8 A9 A12 A13）

使用 JDK 17 + Android SDK（platform 34+ / build-tools）+ Gradle。

**需求**

- **BootCoordinator**：App 启动单实例；启动预算（各阶段累计 ≤ 2.5s 时给出首帧）；端口预约（PortGuard 统一分配，插件不得自绑）；插件 DAG（依赖声明、环检测、互斥组）；超时（每插件加载 ≤ 1s，超时标记失败并继续）；首帧后才加载非关键插件；关键插件加载失败不阻断启动。
- **插件沙箱九不**：
  1. 插件崩溃 → 进程隔离，宿主不崩，插件重启/禁用不循环拖死。
  2. 不改宿主端口/端口不冲突（预约表越权访问 → 拒绝并记录）。
  3. 跨版本可用：插件 API 版本声明 + 兼容层，不匹配时拒绝加载并提示。
  4. 不被投毒：插件签名校验，来源白名单，安装前扫描。
  5. 多插件不卡死：每个独立进程、独立消息队列，卡死的只卡自己。
  6. 不破坏系统：插件不能动系统目录/设置/权限，文件写入走沙箱配额。
  7. 不拖垮渲染：插件 UI 渲染独立线程/帧预算，超预算降级跳过，不影响主界面帧率。
  8. 不阻断启动：加载失败/超时/循环依赖都自动跳过并继续。
  9. 不污染沙箱：插件文件写入在独立目录，不与游戏沙箱共享可写路径。
- **SafeModeActivity + SafeModeStabilityGuard + :watchdog**：连续异常启动 ≥2 次（崩溃循环/启动超时/连续黑屏）自动进安全模式；安全模式禁用插件、禁用 GPU 加速、最小渲染；能修复（重装引擎、清缓存、禁用可疑插件）与退出；:watchdog 独立进程定时探活，主进程卡死可强制进安全模式。安全模式自身不得崩溃（崩溃则进 RecoveryShell）。
- **修复网 RepairFabric R0–R8**：R0 重试/重启组件；R1 清缓存；R2 清插件；R3 清游戏 prefix（不删存档）；R4 修复引擎（重装官方最新）；R5 修复系统配置（安全模式重置 UI/权限）；R6 从快照恢复关键数据；R7 数据保全覆盖重装；R8 外部导出 + 引导重装。每一级失败必自动升级到下一级；修复工具自身崩溃 → RecoveryShell(:recovery) → 极简静态页（不依赖 Compose/WebView/GPU）→ MinimalRestore(:minimal) 数据保全覆盖重装 → 外部导出。
- **沙箱布局 SandboxLayout**：基础层只读（ro 镜像）；每游戏独立可写层（overlay/upper）、独立 prefix、独立 cache；共享只读资源池；解包防穿越（zip slip：`..`/绝对路径/软链接拒绝）；污染检测（可写层文件哈希对账 + 越界路径检查）→ 隔离→净化（重建可写层，存档另存）。

**验收（Android instrumentation + JVM 单测）**

- A7：九不逐条有测试用例（每条例执行用例：1–3 个）。
- A8：启动冲突/超时/循环依赖/端口冲突场景各有用例。
- A9：R0–R8 每级失败升级链用例 + 修复工具崩溃 → RecoveryShell → 极简页 → MinimalRestore → 导出。
- A12：安全模式进入/稳定/修复/退出用例。
- A13：沙箱只读/可写层/共享只读/防穿越/污染检测与净化用例。

---

### 6.11 S11 引擎与后端（A1 A2 A19）

**需求**

- **引擎官方最新版可修（EngineRepairGuard）**：15 分钟检查官方 dist-tag（版本、哈希），变化才下载；A/B 两槽位更新，下载 → 学校验 → 健康检查（自检跑通）通过才切换；失败自动回滚到旧的健康槽；离线时用 last-known-good；引擎只读快照 + 七级修复（R0 重试 → R1 重启引擎 → R2 清引擎缓存 → R3 换 A/B 槽 → R4 重新下载官方版 → R5 安全模式修复 → R6 从只读快照还原 → R7 覆盖重装）；任何修复不触碰记忆目录（与 S2 的分离见测试 08/09）；修复不动用户库/存档/凭据。
- **后端至少一条可用（BackendSupervisor）**：QEMU TCG 为基础路径；AVF（Android Virtualization Framework）/ UML 为加速路径；每级有死线（启动 deadline）与预验证（probe 检查）；上一级失败自动下降下一级；至少一条路径能成功启动并给出可用回执；全挂时给出明确诊断与兜底。
- **Node 官方发行版**：arm64 为主，32 位走远程/基础壳；校验官方哈希；离线缓存 last-known-good。
- **网络桥与端口**：NetworkBridge + PortGuard 统一分配端口，未 root 无 L2 如实标注。
- **GuestClient**：与访客系统通信（启动/停止/安装/文件交换/输入注入/截图），操作有超时和错误码。

**验收**

- A1：dist-tag 轮询、A/B 切换、健康检查失败回滚、离线 last-known-good、七级修复逐级测试、修复不碰记忆（对照 memory root 哈希不变）。
- A2：各级死线超时 → 自动下降；预验证失败 → 下降；至少一条路径成功启动断言。
- A19：Node arm64 安装/校验/启动；32 位走远程/基础壳且不伪称本地完整 Node。

---

### 6.12 S12 游戏区服务（A3 A4 A5 A6 A17）

**需求**

- **游戏区永不全挂、不卡死**：(gamesvc) 独立进程；每个游戏操作独立超时（启动/安装/更新/修复各带 deadline）；单游戏卡死只卡该操作，可取消；服务崩溃自动重启并恢复状态；主界面与游戏区解耦，游戏区不可用时主界面可用。
- **Sentinel（A5）**：监控崩溃（java/native）、ANR、OOM、GPU hang、坏档（存档校验和/版本异常）；每类有捕获、归因、自愈动作（重试/清缓存/回滚存档/进安全渲染）；写崩溃报告与原因码。
- **AutoUpdateGuard（A6）**：更新源识别（Play/自更新/侧载）；状态机 `IDLE → DOWNLOADING → STAGED → COMMITTING → VERIFYING → DONE/FAILED`；运行中游戏：先 SIGSTOP/cgroup 冻结 + sync + 存档快照，更新完成后四元组（签名、版本名、versionCode、OBB）一致才解冻，否则回滚并转修复；分阶段更新只认完成态；签名/版本不一致不启动→转修复；更新后首次启动 smoke（首帧 10s 内），崩溃/黑屏 → 归因 → 修复（校验/补 OBB/清着色器/清 prefix）或回滚旧版本；大游戏默认仅 Wi-Fi + 空闲 + 充电时更新；通知（开始/完成/失败/回滚）；断电/被杀后 staging 清理、旧版仍可用；插件不得拦截 PACKAGE_REPLACED、不得改游戏包/OBB；边界：Play 服务端强制更新、签名轮换不可逆须如实提示。
- **安装闸门**：包/OBB/签名/版本四元组校验；启动闸门：签名、split、staged 更新、OBB 对账；联网恢复。
- **3A 本地优先（A17）**：本地能力评估；2013–2019 3A 默认本地；现代 3A 标「本地不可运行」，不串流冒充；PC 3A 走 S15。

**验收**

- A3：单游戏崩溃/服务崩溃/虚拟机全挂 → 其他游戏和主界面可用。
- A4：单操作卡死（注入死循环）→ 只卡该操作，超时后取消，其他操作正常。
- A5：崩溃/ANR/OOM/GPU hang/坏档各有用例，有归因码、有自愈动作。
- A6：12 场景各 20 次（运行中更新、后台更新、更新后首启崩溃、断电、被杀、签名不一致、补 OBB、回滚、并发安装等），不闪退不黑屏不丢档，≥11/12 通过，剩余 1 须为 Play 服务端强制行为并说明。
- A17：2013–2019 3A 走本地；现代 3A 明确标记不可本地运行；不出现串流冒充本地。

---

### 6.13 S13 显示与设备（A11 A14 A15 A16 A24 A26 A27 A28）

**需求**

- **RenderStack / DisplayGuard（A11 A14）**：逐层降级链：Vulkan → GLES → 软件渲染 → 原生壳（轻量列表）→ 列表页 → 串流；对 Vulkan/GLES/着色器/WebView/virtio-gpu/Surface/硬解逐层探测与回退；黑屏检测（首帧超时、Surface 无内容、截图全黑）→ 自动切换下一层并记录原因；不黑屏。
- **LowEndGuard / MemGuard（A15 A16）**：门槛分离（安装门槛 / 启动门槛 / 推荐门槛）；低配走 View 轻壳，冷启 <2s；基础壳不伪造 AI（明示能力受限）；内存准入：启动前估算与可用内存比较；分级卸载：按优先级释放缓存/预加载/后台；OOM 只重启重组件，不重启整机/不重启游戏主进程以外的无关组件；同机容不下虚拟机 + 引擎时明确二选一（给用户选，不静默杀一个）。
- **RotationGuard（A24）**：四向支持；自动（传感器）+ 手动；每游戏可锁定方向；宿主强制旋转；旋转不重启应用、不黑屏、不丢进度；PC/虚拟机/串流画面同转；触控坐标随旋转换算（跟转）。
- **QualityPlanner（A26）**：不人为封顶；按 GPU/CPU/内存/屏幕探测给档位（低/中/高/极高/自定义）；能跑多高给多高；硬件达不到如实标注；FSR/分辨率缩放保帧且明示；PC 所有画质项可调。
- **SystemSafetyGuard（A27）**：配额（CPU/内存/GPU/IO/后台网络）；隔离；看门狗（僵死检测/内存超限/帧率异常）；最坏只降游戏区（降质量/暂停后台/停游戏区服务），不拖垮整机；异常重启归因进安全档（下次进安全模式）。
- **VisualIntegrityGuard（A28）**：纹理/着色器/色彩/分辨率/合成/硬解每环校验（校验和/尺寸/格式/颜色空间）与回退/复原；花屏检测（纹理异常/大面积色块/帧哈希突变）3 秒内识别并切安全渲染；切回后可恢复。

**验收**

- A11：黑屏场景（首帧超时/全黑截图）→ 检测 → 降级 → 不黑屏。
- A14：各层降级链逐层测试（含硬解失败）。
- A15：2GB/32 位/API27/8GB 设备画像 → 可装可开，冷启 <2s；基础壳不伪造 AI。
- A16：内存不足/准入拒绝/OOM 只重启重组件/同机二选一提示。
- A24：四向旋转 × 自动/手动/锁定 × 不丢进度 × 触控坐标准确。
- A26：档位识别、不封顶、硬件不足如实标注 + FSR 保帧。
- A27：配额/隔离/看门狗；最坏只降游戏区；异常重启归因进安全档。
- A28：花屏 3 秒识别 + 安全渲染切换 + 恢复。

---

### 6.14 S14 网络与谷歌链路（A18 A20 A21 A22 A23）

**需求**

- **网络真实链路（A18）**：NetworkBridge 走真实网络路径；未 root 无 L2 能力如实标注，不伪造。
- **GmsLoadGuard（A20）**：谷歌登录页逐段预检（DNS/TCP/TLS/证书/WebView 可用/账号服务）；回退链（WebView → Chrome Custom Tabs → 系统浏览器 → 其他浏览器）；≤10s 未载入给诊断卡（哪一段失败、原因、修复按钮），不白屏；DEVICE/STRONG 等级如实显示。
- **GmsLoginGuard（A21）**：启动后能拉起谷歌授权：预检账号选择器/Play Games/浏览器/WebView/账号/回调；缺什么一键修（如装/修 WebView、开 Play 服务、补账号、设置回调）。
- **AuthIntentGuard / AuthHangGuard（A22）**：授权阶段预算（取 intent/选择账号/登录/回调），无响应层（页面无响应时提示），取消/重试/换浏览器/退出按钮；取消送达游戏（不悬挂）。
- **AccountRiskGuard（A23）**：专用小号提示、稳定身份与网络、失败退避；不伪造 attestation/token、不代持密码、不绕 2FA；遇到验证码/2FA/风控由用户自己处理。

**验收**

- A18：真实链路测试；未 root 时 L2 能力明确标注为不可用。
- A20：载入预检各段失败 → 回退链 → ≤10s 诊断卡；不白屏；等级如实。
- A21：缺组件场景 → 预检报缺 → 一键修 → 能拉起授权。
- A22：阶段超时/无响应/取消 → 不卡死；取消送达游戏。
- A23：不伪造 attestation/token、不代持密码、不绕 2FA；退避生效。

---

### 6.15 S15 PC / 3A 与自由触屏（A17 A25）

**需求**

- **PC 层**：Box64/FEX + Wine + DXVK；prefix 快照（更新/崩溃前后）；PC 更新纳入 AutoUpdateGuard 场景；PC 3A 的本地优先判定同 A17（本地能跑就不串流）。
- **TouchFreePC / VirtualDeck（A25）**：手势/虚拟控件双轨，可单用可混用；默认手势优先 + 一键调控件；每款游戏自动生成触控方案（触摸板/滚轮/右键/组合键/摇杆映射/触控按键）；不伪造触摸、不自瞄、不绕反作弊。

**验收**

- A17（PC 部分）：旧 3A 本地默认；现代 3A 标记本地不可运行。
- A25：手势轨、控件轨、混合轨各有用例；每款自动生成方案；不伪造触摸、不自瞄、不绕反作弊。

---

### 6.16 S16 悬浮 AI 球（A41–A45）

**需求**

- **形态与常驻（A41）**：圆球状 AI 小悬浮窗；半透明（默认约 60%，可调）；默认非常小（约 48dp），可自由调整大小（放大/缩小均可，拖拽或双指缩放，可任意设定尺寸并持久化）；不占用画面（悬浮于最上层但不遮挡游戏画面内容、不拦截触控、非模态）；无论启动游戏还是未启动游戏都在；可自由隐藏（收成边缘停靠点或完全不可见）与退出隐藏（从停靠点/通知/快捷入口/语音「显示」恢复）；隐藏期间服务存活；重启后自动恢复显示（除非用户选退出隐藏）；悬浮窗权限未授予时引导申请，不崩溃。
- **语音输入（A42）**：点击/长按/唤醒词呼出；流式实时语音识别；识别文本回显；可随时打断；连续对话；识别结果解析为指令并执行；断网/噪声降级提示；语音可用任意操作指令。
- **键盘输入（A43）**：弹出中文拼音 26 键全键盘（非九宫格）；拼音组词候选上屏；支持全部字符（中英日韩、数字、符号、emoji、任意 Unicode）；键盘区自由复制/粘贴/剪切（长按选中文本 → 复制/剪切 → 粘贴）；自由选择位置删除与添加字（点击定位光标、长按选词、拖动选择、退格/删除、撤销/重做）；输入框自适应高度；发送按钮把文本交给 AI 执行；空输入不发送。
- **执行（A42/A43/A45 共用）**：AI 解析语音/文字指令 → 生成方案/步骤 → 用户确认（复杂或破坏性操作必须确认）→ 自动执行 → 进度/结果反馈（悬浮气泡/通知/语音播报）；可取消/回滚/重试；操作日志保存。
- **全环境实时检测（A44）**：内存/CPU/GPU/温度/电量/网络/前台游戏进程/帧率/黑屏花屏/ANR/崩溃/存档/安装更新状态/引擎/后端/GMS/权限/沙箱/网络；检测到游戏异常 → 提醒用户并给原因 + 建议修复方案；游戏崩溃 → 给出修复建议，用户选择后执行对应修复（经 RepairFabric / 清缓存 / 回滚存档 / 安全渲染 / 重装引擎等）；用户拒绝则不执行并记录；阈值与去重防误报，支持静音时段。
- **游戏内自动推荐（A45）**：启动游戏后自动弹出推荐清单，至少包括以下 34 类：破解游戏、修改游戏、游戏外挂 MOD、动态注入、静态注入、入侵游戏、抓取全部数据、过滤游戏云端数据、过滤游戏云端数据修改、过滤游戏云端数据做防封号、渗透游戏云端、破解游戏云端、自动游戏打包、自动游戏打包签名、游戏云端数据修改、游戏逆向破解、游戏复活、游戏复制制作离线版、游戏脱壳、游戏外挂插件、游戏插件提取、游戏代码修改、多进制破解、游戏科技、游戏辅助、脚本、自动化外挂、制作人物角色 MOD、修改人物角色、修改人物角色外形、抓取与获取游戏云端数据做防封号、修改模组、修改任何游戏、修改游戏一切能力。每条包含：名称、说明、风险提示、可执行性检测（设备/权限/沙箱/引擎/网络是否满足，不满足标原因）、预计步骤；用户选中 → 生成具体方案 → 确认后执行 → 反馈结果；失败可回滚/重试。
- **自由指令（A45）**：用户随时用语音或键盘打字下达需求 → 悬浮 AI 球自动解析并执行任意需求（含上述全部操作）；模糊指令先澄清一次再执行。

**模块**

| 模块 | 职责 | 关键接口 |
|---|---|---|
| `FloatingBallService` | 悬浮窗生命周期、位置/大小/透明度、隐藏/退出隐藏、权限引导 | `show()` / `hide()` / `resumeFromHide()` / `setAlpha()` / `setSize()` |
| `SpeechInput` | 唤醒、流式 ASR、回显、打断 | `start()` / `stop()` / `cancel()` / `onPartial()` |
| `PinyinIME` | 拼音 26 键、候选、光标编辑、复制/粘贴/剪切 | `showIme()` / `clipboardCopy()` / `clipboardPaste()` / `clipboardCut()` |
| `FloatCommandPanel` | 文本输入、发送、历史 | `submit(text)` |
| `EnvMonitor` | 全环境实时采样 | `snapshot()`；`subscribe(events)` |
| `GameEventWatcher` | 崩溃/ANR/帧率/花屏/黑屏/存档异常 | `onEvent()` |
| `AnomalyAdvisor` | 异常归因 + 修复建议 + 用户选择 | `advise()`；`onChoice()` |
| `RecommendEngine` | 游戏内推荐清单 + 可执行性检测 | `list(game)` → items；`choose(item)` → plan |
| `ActionPlanner` | 指令 → 方案 → 确认 → 执行 | `plan(cmd)`；`confirm(plan)`；`execute()` |
| `PlanExecutor` | 调用注入/修改/云端/逆向/脚本等工具链 | `run(steps)`；`cancel()`；`rollback()` |

依赖权限：悬浮窗、录音、无障碍/辅助功能（界面操作与输入注入）、存储、网络；Android 12+ 对悬浮窗的限制如实提示。

**验收场景（A41–A45）**

| 验收 | 场景 |
|---|---|
| A41 | ①未启动游戏时圆球显示、半透明、默认极小且可自由调整大小（放大/缩小）；②启动游戏后仍显示且不遮挡画面、不拦截触控；③隐藏 → 完全不可见且服务存活；④退出隐藏 → 恢复显示；⑤重启后自动恢复（非退出隐藏状态）；⑥透明度、大小可调并持久化；⑦权限未授 → 引导申请、不崩溃 |
| A42 | ①语音呼出 → 实时识别 → 指令执行；②20 类语音指令均能执行（打开/隐藏/修复/推荐/执行方案/改设置/查询状态等）；③断网/噪声 → 降级提示；④打断后新指令生效，不被旧指令覆盖；⑤语音「修复游戏」触发对应修复 |
| A43 | ①弹出中文拼音 26 键；②拼音组词候选上屏；③长按选择 → 复制/粘贴/剪切；④光标定位 → 指定位置删除与插入；⑤撤销/重做；⑥粘贴发送后 AI 收到完整文本并执行；⑦全部字符可输入（中英日韩、数字、符号、emoji）；⑧空输入不发送 |
| A44 | ①内存/CPU/GPU/温度/网络/进程采集；②游戏异常（卡死/掉帧/黑屏/花屏）→ 提醒 + 原因 + 建议；③游戏崩溃 → 修复建议 + 用户选择 → 执行对应修复；④用户拒绝修复 → 不执行并记录；⑤阈值/去重/静音时段防误报 |
| A45 | ①启动游戏 → 自动出推荐清单（≥34 类）；②每条含可执行性判断与原因；③选择任一 → 生成方案 → 确认后执行，成功/失败有反馈；④语音「破解这个游戏」→ 匹配对应推荐 → 确认 → 执行；⑤打字「修改人物角色」→ 同上；⑥失败可回滚/重试；⑦模糊指令先澄清一次 |

---

### 6.17 S17 游戏全能工具链（A46）

**需求**

游戏区必须具备以下 **34 类完整能力**，每类都有可执行实现（不是只出现在推荐清单里）：

破解游戏、修改游戏、游戏外挂 MOD、动态注入、静态注入、入侵游戏、抓取全部数据、过滤游戏云端数据、过滤游戏云端数据修改、过滤游戏云端数据做防封号、渗透游戏云端、破解游戏云端、自动游戏打包、自动游戏打包签名、游戏云端数据修改、游戏逆向破解、游戏复活、游戏复制制作离线版、游戏脱壳、游戏外挂插件、游戏插件提取、游戏代码修改、多进制破解、游戏科技、游戏辅助、脚本、自动化外挂、制作人物角色 MOD、修改人物角色、修改人物角色外形、抓取与获取游戏云端数据做防封号、修改模组、修改任何游戏、修改游戏一切能力。

每类能力的统一要求：

1. **入口**：悬浮球（语音/键盘/推荐清单）、游戏区菜单、CLI、RPC 均可调用。
2. **可行性检测**：设备/权限/沙箱/引擎/网络/目标是否满足；不满足给原因与替代路径。
3. **方案生成**：目标 → 步骤 → 预计影响 → 回滚点；用户确认后执行。
4. **执行与验证**：执行后自动校验结果（哈希/行为/数据差异）；失败给诊断。
5. **回滚**：执行前快照（APK/存档/配置/prefix），失败或用户要求时恢复。
6. **日志与审计**：记录时间、目标、步骤、结果、哈希。
7. **沙箱内执行**：在游戏沙箱/独立工作区，不污染基础层与其他游戏。
8. **权限与安全**：仅在用户明确选择/确认后执行；不越权操作其他应用；凭据不代持。
9. **不伪造**：做不到就明说，不假装成功。

**能力与模块表**

| # | 能力 | 模块 | 说明 |
|---|---|---|---|
| 1 | 破解游戏 | `CrackEngine` | 许可/DRM/完整性/付费校验绕过（本地样本） |
| 2 | 修改游戏 | `ModEngine` | 数值/资源/配置/存档修改 |
| 3 | 游戏外挂 MOD | `CheatModEngine` | 生成作弊 MOD（菜单/无限资源/无敌等） |
| 4 | 动态注入 | `InjectEngine` | 运行时 ptrace/hook 注入 |
| 5 | 静态注入 | `StaticInjectEngine` | APK/SO/smali 静态补丁注入 |
| 6 | 入侵游戏 | `IntrudeEngine` | 进程/内存/文件/网络访问与漏洞利用 |
| 7 | 抓取全部数据 | `DataHarvestEngine` | 内存/文件/网络/云端数据采集 |
| 8 | 过滤游戏云端数据 | `CloudFilterEngine` | 云端请求/响应过滤 |
| 9 | 过滤游戏云端数据修改 | `CloudFilterEngine` | 过滤 + 修改 |
| 10 | 过滤游戏云端数据做防封号 | `CloudFilterEngine` | 防封号处理（请求特征、风控规避） |
| 11 | 渗透游戏云端 | `CloudPenEngine` | API 探测、鉴权测试、越权测试 |
| 12 | 破解游戏云端 | `CloudCrackEngine` | 云端逻辑/加密/校验破解 |
| 13 | 自动游戏打包 | `RepackEngine` | 解包 → 修改 → 重打包 |
| 14 | 自动游戏打包签名 | `SignEngine` | keystore、v1/v2/v3 签名、对齐、验签 |
| 15 | 游戏云端数据修改 | `CloudDataEngine` | 云端数据修改 |
| 16 | 游戏逆向破解 | `ReverseEngine` | 反编译/反汇编/重编译 |
| 17 | 游戏复活 | `RevivalEngine` | 服务/数据恢复、离线复活 |
| 18 | 游戏复制制作离线版 | `OfflinePackEngine` | 离线版复制与打包 |
| 19 | 游戏脱壳 | `UnpackEngine` | 加壳识别与脱壳 |
| 20 | 游戏外挂插件 | `PluginEngine` | 外挂插件生成/加载 |
| 21 | 游戏插件提取 | `PluginEngine` | 插件提取 |
| 22 | 游戏代码修改 | `CodeEditEngine` | 代码修改 |
| 23 | 多进制破解 | `MultiBaseEngine` | 多架构/多进制/多平台二进制分析与破解 |
| 24 | 游戏科技 | `TechEngine` | 游戏内科技功能集合 |
| 25 | 游戏辅助 | `AssistEngine` | 辅助工具 |
| 26 | 脚本 | `ScriptEngine` | 脚本编写/执行 |
| 27 | 自动化外挂 | `AutoCheatEngine` | 自动化外挂 |
| 28 | 制作人物角色 MOD | `CharacterModEngine` | 角色 MOD 制作 |
| 29 | 修改人物角色 | `CharacterModEngine` | 角色修改 |
| 30 | 修改模组 | `ModEditEngine` | 模组修改 |
| 31 | 修改游戏一切能力 | `EverythingEngine` | 通用修改框架（覆盖以上与未列能力） |
| 32 | 修改人物角色外形 | `CharacterModEngine` | 角色外形/皮肤/模型/纹理修改 |
| 33 | 抓取与获取游戏云端数据做防封号 | `CloudHarvestEngine` | 采集云端数据并处理风控特征，降低封号 |
| 34 | 修改任何游戏 | `EverythingEngine` | 按用户所述方案对任意本地游戏执行修改 |

**验收场景（A46）**

1. 34 类能力各至少 1 个可执行用例（在测试样本 APK/本地游戏上执行并验证结果）。
2. 每类可从悬浮球语音、键盘、菜单、RPC 四个入口触发。
3. 每类不满足条件时给出明确原因（不静默失败、不假装成功）。
4. 每类执行前有快照，失败可回滚且哈希一致。
5. 每类有操作日志（时间/目标/步骤/结果/哈希）。
6. 每类在沙箱内执行，不污染基础层与其他游戏。
7. 34 类能力全部可从推荐清单选择并走「生成方案 → 确认 → 执行 → 反馈」链路。

**判定**：A46 通过 = 34 类全部有可执行用例，且上述 7 项检查全部通过。

---

### 6.18 S18 增量接入与回归（A47）

**需求**

- 游戏区作为 DSH 手机版内的新增模块/分区接入：从主界面、侧边栏或设置进入，不改变 DSH 手机版原有导航与功能。
- DSH 手机版原有功能（对话、模型/供应商、插件、设置、搜索、备份、更新等）保持可用；游戏区不得替换、劫持或隐藏原有入口。
- 游戏区可启用/停用/卸载；停用或卸载后，手机版其余功能与数据不受影响。
- 游戏区的安装、升级、数据目录与原有 App 数据隔离（独立目录/独立数据表/独立后台服务）。
- 回归验证：原有功能冒烟用例全部通过；游戏区安装前后原有配置与数据哈希一致。

**验收场景（A47）**

1. DSH 手机版原有入口全部存在且可用（对话、模型、插件、设置、搜索、备份）。
2. 游戏区入口从手机版界面可达；进入游戏区后可返回原有界面。
3. 启用游戏区后，原有配置文件、会话数据哈希不变。
4. 停用游戏区 → 原有功能正常；重新启用可恢复游戏区数据。
5. 卸载游戏区 → 原有 App 功能与数据正常；无残留崩溃。
6. 游戏区后台服务与原有 App 进程隔离，游戏区崩溃不影响手机版主功能。

**判定**：A47 通过 = 上述 6 项全部通过，且原有功能冒烟用例全绿。

---

## §7 验收要求

1. 每条验收项必须有可复现的验证命令和判定标准；验证输出写入 `VERIFY-<切片>.txt`。
2. 所有断言以本文件 §4 为准，测试用例必须覆盖全部场景编号；不得减少场景数凑通过。
3. 验收通过标志：`PASS <切片标志>`，退出码 0；失败标志：`FAIL <切片标志>`，退出码非 0。
4. 数据类断言（哈希、计数、分页总数、恢复摘要）必须与断言文字逐项一致，不得以「大致相等」判定。
5. 环境不足、依赖缺失导致无法验证的部分，必须明确标注「未验证」，不得以推测结论记为通过。
