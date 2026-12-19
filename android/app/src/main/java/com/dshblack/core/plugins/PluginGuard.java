package com.dshblack.core.plugins;

import java.nio.file.Path;
import java.nio.file.Paths;
import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.Deque;
import java.util.EnumSet;
import java.util.HashMap;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;

/**
 * Plugin sandbox gate implementing the nine "no"s of S10 / A7.
 *
 * <p>Pure Java (no android.* imports). Given a plugin descriptor and the host policy it returns a
 * structured list of {@link Violation}s, one group per rule. A plugin is allowed only when the
 * violation list is empty.</p>
 *
 * <table>
 *   <caption>Rules</caption>
 *   <tr><th>Rule</th><th>Spec</th><th>What is checked</th></tr>
 *   <tr><td>1 NO_HOST_CRASH</td><td>插件崩溃 → 进程隔离，宿主不崩，插件重启/禁用不循环拖死</td>
 *       <td>separateProcess, no crash handler installed in host, maxRestartsPerHour bounded</td></tr>
 *   <tr><td>2 NO_PORT_TAMPERING</td><td>不改宿主端口/端口不冲突</td>
 *       <td>no self-bind, requested ports are unprivileged and not host-reserved</td></tr>
 *   <tr><td>3 API_COMPATIBLE</td><td>跨版本可用：API 版本声明 + 兼容层</td>
 *       <td>declared API within host range, plugin's min host API satisfied</td></tr>
 *   <tr><td>4 NO_POISONING</td><td>不被投毒：签名校验、来源白名单、安装前扫描</td>
 *       <td>signed &amp; valid signature, whitelisted source, clean pre-install scan</td></tr>
 *   <tr><td>5 NO_CONCURRENCY_STALL</td><td>多插件不卡死：独立进程、独立消息队列</td>
 *       <td>own message queue, load timeout within limit</td></tr>
 *   <tr><td>6 NO_SYSTEM_DAMAGE</td><td>不破坏系统：不动系统目录/设置/权限，写入走沙箱配额</td>
 *       <td>no forbidden permissions, dangerous permissions need explicit user confirmation,
 *           write quota within limit</td></tr>
 *   <tr><td>7 NO_RENDER_STALL</td><td>不拖垮渲染：独立线程/帧预算，超预算降级跳过</td>
 *       <td>separate render thread, frame budget in range, degrade-on-overrun</td></tr>
 *   <tr><td>8 NO_BOOT_BLOCKING</td><td>不阻断启动：失败/超时/循环依赖自动跳过并继续</td>
 *       <td>not loaded on main thread, not a blocking critical task, no dependency cycle</td></tr>
 *   <tr><td>9 NO_SANDBOX_POLLUTION</td><td>不污染沙箱：写入独立目录，不与游戏沙箱共享可写路径</td>
 *       <td>plugin id is a safe path segment, every write path stays under the assigned plugin
 *           directory and never overlaps the game sandbox writable roots</td></tr>
 * </table>
 */
public final class PluginGuard {

    private PluginGuard() {
    }

    // ------------------------------------------------------------------ rules & violations

    /** The nine "no"s. */
    public enum Rule {
        NO_HOST_CRASH(1, "插件崩溃不拖垮宿主"),
        NO_PORT_TAMPERING(2, "不篡改宿主端口"),
        API_COMPATIBLE(3, "跨版本可用"),
        NO_POISONING(4, "不被投毒"),
        NO_CONCURRENCY_STALL(5, "多插件不卡死"),
        NO_SYSTEM_DAMAGE(6, "不破坏系统"),
        NO_RENDER_STALL(7, "不拖垮渲染"),
        NO_BOOT_BLOCKING(8, "不阻断启动"),
        NO_SANDBOX_POLLUTION(9, "不污染沙箱");

        private final int number;
        private final String title;

        Rule(int number, String title) {
            this.number = number;
            this.title = title;
        }

        public int number() {
            return number;
        }

        public String title() {
            return title;
        }
    }

    /** One structured rule violation. */
    public static final class Violation {
        private final Rule rule;
        private final String code;
        private final String message;

        public Violation(Rule rule, String code, String message) {
            this.rule = rule;
            this.code = code;
            this.message = message;
        }

        public Rule rule() {
            return rule;
        }

        public String code() {
            return code;
        }

        public String message() {
            return message;
        }

        @Override
        public String toString() {
            return "[" + rule.number() + " " + rule.name() + "] " + code + ": " + message;
        }
    }

    /** Result of evaluating one plugin. */
    public static final class Report {
        private final String pluginId;
        private final List<Violation> violations;
        private final EnumSet<Rule> checkedRules;

        Report(String pluginId, List<Violation> violations) {
            this.pluginId = pluginId;
            this.violations = Collections.unmodifiableList(new ArrayList<>(violations));
            this.checkedRules = EnumSet.allOf(Rule.class);
        }

        public String pluginId() {
            return pluginId;
        }

        /** True when all nine checks produced no violation. */
        public boolean allowed() {
            return violations.isEmpty();
        }

        public List<Violation> violations() {
            return violations;
        }

        public List<Violation> violationsFor(Rule rule) {
            List<Violation> out = new ArrayList<>();
            for (Violation v : violations) {
                if (v.rule() == rule) {
                    out.add(v);
                }
            }
            return out;
        }

        public boolean hasViolation(Rule rule) {
            for (Violation v : violations) {
                if (v.rule() == rule) {
                    return true;
                }
            }
            return false;
        }

        public boolean rulePassed(Rule rule) {
            return checkedRules.contains(rule) && !hasViolation(rule);
        }

        public Set<Rule> passedRules() {
            EnumSet<Rule> passed = EnumSet.allOf(Rule.class);
            for (Violation v : violations) {
                passed.remove(v.rule());
            }
            return passed;
        }

        public Set<String> violationCodes() {
            Set<String> codes = new LinkedHashSet<>();
            for (Violation v : violations) {
                codes.add(v.code());
            }
            return codes;
        }

        @Override
        public String toString() {
            if (violations.isEmpty()) {
                return "Report{" + pluginId + ": allowed}";
            }
            return "Report{" + pluginId + ": rejected, " + violations + "}";
        }
    }

    // ------------------------------------------------------------------ host policy

    /** Host-side limits and allow-lists. Mutable only through the builder before use. */
    public static final class HostPolicy {
        int hostApiVersion = 2;
        int minSupportedPluginApiVersion = 1;
        final Set<String> allowedSources = new LinkedHashSet<>(Arrays.asList("official", "store"));
        final Set<Integer> hostReservedPorts = new LinkedHashSet<>();
        long maxPluginLoadMs = 1000L;
        int maxRestartsPerHour = 3;
        long maxFrameBudgetMs = 16L;
        final Set<String> dangerousPermissions = new LinkedHashSet<>(Arrays.asList(
                "android.permission.SYSTEM_ALERT_WINDOW",
                "android.permission.RECORD_AUDIO",
                "android.permission.CAMERA",
                "android.permission.READ_CONTACTS",
                "android.permission.ACCESS_FINE_LOCATION",
                "android.permission.REQUEST_INSTALL_PACKAGES",
                "android.permission.POST_NOTIFICATIONS"));
        final Set<String> forbiddenPermissions = new LinkedHashSet<>(Arrays.asList(
                "android.permission.WRITE_SECURE_SETTINGS",
                "android.permission.MANAGE_EXTERNAL_STORAGE",
                "android.permission.INSTALL_PACKAGES",
                "android.permission.DELETE_PACKAGES",
                "android.permission.CHANGE_CONFIGURATION",
                "android.permission.MOUNT_UNMOUNT_FILESYSTEMS"));
        String pluginsRoot = "/data/user/0/com.dshblack.app/files/plugins";
        final List<String> gameSandboxWritableRoots = new ArrayList<>(Arrays.asList(
                "/data/user/0/com.dshblack.app/files/games/overlays",
                "/data/user/0/com.dshblack.app/files/games/saves"));
        long maxPluginQuotaBytes = 64L * 1024L * 1024L;
        final Map<String, List<String>> pluginDependencies = new LinkedHashMap<>();

        private HostPolicy() {
        }

        public static Builder builder() {
            return new Builder(new HostPolicy());
        }

        public static HostPolicy defaults() {
            return new HostPolicy();
        }

        public static final class Builder {
            private final HostPolicy p;

            private Builder(HostPolicy p) {
                this.p = p;
            }

            public Builder hostApiVersion(int v) {
                p.hostApiVersion = v;
                return this;
            }

            public Builder minSupportedPluginApiVersion(int v) {
                p.minSupportedPluginApiVersion = v;
                return this;
            }

            public Builder allowedSources(String... sources) {
                p.allowedSources.clear();
                Collections.addAll(p.allowedSources, sources);
                return this;
            }

            public Builder hostReservedPorts(int... ports) {
                p.hostReservedPorts.clear();
                for (int port : ports) {
                    p.hostReservedPorts.add(port);
                }
                return this;
            }

            public Builder maxPluginLoadMs(long v) {
                p.maxPluginLoadMs = v;
                return this;
            }

            public Builder maxRestartsPerHour(int v) {
                p.maxRestartsPerHour = v;
                return this;
            }

            public Builder maxFrameBudgetMs(long v) {
                p.maxFrameBudgetMs = v;
                return this;
            }

            public Builder pluginsRoot(String root) {
                p.pluginsRoot = root;
                return this;
            }

            public Builder gameSandboxWritableRoot(String root) {
                p.gameSandboxWritableRoots.add(root);
                return this;
            }

            public Builder maxPluginQuotaBytes(long v) {
                p.maxPluginQuotaBytes = v;
                return this;
            }

            public Builder pluginDependencies(String pluginId, String... deps) {
                p.pluginDependencies.put(pluginId, Arrays.asList(deps));
                return this;
            }

            public Builder forbiddenPermission(String permission) {
                p.forbiddenPermissions.add(permission);
                return this;
            }

            public Builder dangerousPermission(String permission) {
                p.dangerousPermissions.add(permission);
                return this;
            }

            public HostPolicy build() {
                return p;
            }
        }
    }

    // ------------------------------------------------------------------ plugin descriptor

    /** Declarative description of a plugin as found in its manifest / install record. */
    public static final class PluginDescriptor {
        final String id;
        String version = "1.0.0";
        int declaredApiVersion = 2;
        int minHostApiVersion = 1;
        boolean signed = true;
        boolean signatureValid = true;
        String source = "official";
        boolean scanClean = true;
        boolean separateProcess = true;
        boolean separateMessageQueue = true;
        int maxRestartsPerHour = 2;
        boolean crashHandlerInHost = false;
        boolean selfBindPorts = false;
        final Set<Integer> requestedPorts = new LinkedHashSet<>();
        final Set<String> declaredPermissions = new LinkedHashSet<>();
        final Set<String> confirmedPermissions = new LinkedHashSet<>();
        final List<String> writePaths = new ArrayList<>();
        long quotaBytes = 0L;
        boolean rendersUi = false;
        boolean separateRenderThread = true;
        long renderFrameBudgetMs = 0L;
        boolean degradeWhenOverBudget = true;
        boolean loadOnMainThread = false;
        long loadTimeoutMs = 800L;
        boolean blockingCritical = false;
        final List<String> dependencies = new ArrayList<>();

        private PluginDescriptor(String id) {
            this.id = id;
        }

        public static Builder builder(String id) {
            return new Builder(new PluginDescriptor(id));
        }

        public String id() {
            return id;
        }

        public static final class Builder {
            private final PluginDescriptor d;

            private Builder(PluginDescriptor d) {
                this.d = d;
            }

            public Builder version(String v) {
                d.version = v;
                return this;
            }

            public Builder api(int declaredApiVersion, int minHostApiVersion) {
                d.declaredApiVersion = declaredApiVersion;
                d.minHostApiVersion = minHostApiVersion;
                return this;
            }

            public Builder signed(boolean signed, boolean signatureValid) {
                d.signed = signed;
                d.signatureValid = signatureValid;
                return this;
            }

            public Builder source(String source) {
                d.source = source;
                return this;
            }

            public Builder scanClean(boolean v) {
                d.scanClean = v;
                return this;
            }

            public Builder separateProcess(boolean v) {
                d.separateProcess = v;
                return this;
            }

            public Builder separateMessageQueue(boolean v) {
                d.separateMessageQueue = v;
                return this;
            }

            public Builder maxRestartsPerHour(int v) {
                d.maxRestartsPerHour = v;
                return this;
            }

            public Builder crashHandlerInHost(boolean v) {
                d.crashHandlerInHost = v;
                return this;
            }

            public Builder selfBindPorts(boolean v) {
                d.selfBindPorts = v;
                return this;
            }

            public Builder port(int port) {
                d.requestedPorts.add(port);
                return this;
            }

            public Builder permission(String permission) {
                d.declaredPermissions.add(permission);
                return this;
            }

            public Builder confirmedPermission(String permission) {
                d.confirmedPermissions.add(permission);
                return this;
            }

            public Builder writePath(String path) {
                d.writePaths.add(path);
                return this;
            }

            public Builder quotaBytes(long v) {
                d.quotaBytes = v;
                return this;
            }

            public Builder rendersUi(boolean v) {
                d.rendersUi = v;
                return this;
            }

            public Builder separateRenderThread(boolean v) {
                d.separateRenderThread = v;
                return this;
            }

            public Builder renderFrameBudgetMs(long v) {
                d.renderFrameBudgetMs = v;
                return this;
            }

            public Builder degradeWhenOverBudget(boolean v) {
                d.degradeWhenOverBudget = v;
                return this;
            }

            public Builder loadOnMainThread(boolean v) {
                d.loadOnMainThread = v;
                return this;
            }

            public Builder loadTimeoutMs(long v) {
                d.loadTimeoutMs = v;
                return this;
            }

            public Builder blockingCritical(boolean v) {
                d.blockingCritical = v;
                return this;
            }

            public Builder dependencies(String... ids) {
                if (ids != null) {
                    for (String id : ids) {
                        if (id != null) {
                            d.dependencies.add(id);
                        }
                    }
                }
                return this;
            }

            public PluginDescriptor build() {
                return d;
            }
        }
    }

    // ------------------------------------------------------------------ evaluation

    /** Runs all nine checks. */
    public static Report evaluate(PluginDescriptor plugin, HostPolicy policy) {
        if (plugin == null || policy == null) {
            throw new IllegalArgumentException("plugin and policy must not be null");
        }
        List<Violation> violations = new ArrayList<>();
        checkHostCrash(plugin, policy, violations);
        checkPorts(plugin, policy, violations);
        checkVersion(plugin, policy, violations);
        checkPoisoning(plugin, policy, violations);
        checkConcurrency(plugin, policy, violations);
        checkSystem(plugin, policy, violations);
        checkRender(plugin, policy, violations);
        checkBoot(plugin, policy, violations);
        checkSandbox(plugin, policy, violations);
        return new Report(plugin.id, violations);
    }

    // 1. 插件崩溃 → 进程隔离，宿主不崩，插件重启/禁用不循环拖死
    private static void checkHostCrash(PluginDescriptor p, HostPolicy policy, List<Violation> out) {
        Rule rule = Rule.NO_HOST_CRASH;
        if (!p.separateProcess) {
            out.add(new Violation(rule, "isolated-process-required",
                    "插件必须在独立进程中运行，不能与宿主同进程"));
        }
        if (p.crashHandlerInHost) {
            out.add(new Violation(rule, "host-crash-handler",
                    "插件不能在宿主进程内安装崩溃处理器"));
        }
        if (p.maxRestartsPerHour > policy.maxRestartsPerHour) {
            out.add(new Violation(rule, "restart-loop-risk",
                    "每小时重启次数 " + p.maxRestartsPerHour + " 超过上限 " + policy.maxRestartsPerHour
                            + "，可能循环拖死宿主"));
        }
    }

    // 2. 不改宿主端口/端口不冲突（预约表越权访问 → 拒绝并记录）
    private static void checkPorts(PluginDescriptor p, HostPolicy policy, List<Violation> out) {
        Rule rule = Rule.NO_PORT_TAMPERING;
        if (p.selfBindPorts) {
            out.add(new Violation(rule, "self-bind-forbidden",
                    "插件不得自行绑定端口，必须通过 PortGuard 预约"));
        }
        for (int port : p.requestedPorts) {
            if (port < 1024 || port > 65535) {
                out.add(new Violation(rule, "port-not-allowed",
                        "端口 " + port + " 不在允许范围 1024-65535"));
            } else if (policy.hostReservedPorts.contains(port)) {
                out.add(new Violation(rule, "host-port-conflict",
                        "端口 " + port + " 已被宿主预约"));
            }
        }
    }

    // 3. 跨版本可用：插件 API 版本声明 + 兼容层，不匹配时拒绝加载并提示
    private static void checkVersion(PluginDescriptor p, HostPolicy policy, List<Violation> out) {
        Rule rule = Rule.API_COMPATIBLE;
        if (p.declaredApiVersion < policy.minSupportedPluginApiVersion) {
            out.add(new Violation(rule, "api-too-old",
                    "插件声明的 API 版本 " + p.declaredApiVersion + " 低于宿主最低支持版本 "
                            + policy.minSupportedPluginApiVersion));
        }
        if (p.declaredApiVersion > policy.hostApiVersion) {
            out.add(new Violation(rule, "api-too-new",
                    "插件声明的 API 版本 " + p.declaredApiVersion + " 高于宿主 API 版本 "
                            + policy.hostApiVersion + "，拒绝加载，请升级宿主或插件"));
        }
        if (p.minHostApiVersion > policy.hostApiVersion) {
            out.add(new Violation(rule, "host-too-old",
                    "插件要求宿主 API 至少 " + p.minHostApiVersion + "，当前宿主为 "
                            + policy.hostApiVersion));
        }
    }

    // 4. 不被投毒：插件签名校验，来源白名单，安装前扫描
    private static void checkPoisoning(PluginDescriptor p, HostPolicy policy, List<Violation> out) {
        Rule rule = Rule.NO_POISONING;
        if (!p.signed) {
            out.add(new Violation(rule, "unsigned",
                    "插件未签名"));
        } else if (!p.signatureValid) {
            out.add(new Violation(rule, "bad-signature",
                    "插件签名校验失败"));
        }
        if (p.source == null || !policy.allowedSources.contains(p.source)) {
            out.add(new Violation(rule, "source-not-whitelisted",
                    "插件来源 '" + p.source + "' 不在白名单 " + policy.allowedSources + " 内"));
        }
        if (!p.scanClean) {
            out.add(new Violation(rule, "preinstall-scan-failed",
                    "安装前扫描未通过"));
        }
    }

    // 5. 多插件不卡死：每个独立进程、独立消息队列，卡死的只卡自己
    private static void checkConcurrency(PluginDescriptor p, HostPolicy policy, List<Violation> out) {
        Rule rule = Rule.NO_CONCURRENCY_STALL;
        if (!p.separateMessageQueue) {
            out.add(new Violation(rule, "shared-message-queue",
                    "插件必须使用独立消息队列，不能共享宿主队列"));
        }
        if (p.loadTimeoutMs <= 0L || p.loadTimeoutMs > policy.maxPluginLoadMs) {
            out.add(new Violation(rule, "load-timeout-invalid",
                    "插件加载超时 " + p.loadTimeoutMs + "ms 必须在 (0, " + policy.maxPluginLoadMs + "] 内"));
        }
    }

    // 6. 不破坏系统：插件不能动系统目录/设置/权限，文件写入走沙箱配额
    private static void checkSystem(PluginDescriptor p, HostPolicy policy, List<Violation> out) {
        Rule rule = Rule.NO_SYSTEM_DAMAGE;
        for (String permission : p.declaredPermissions) {
            if (policy.forbiddenPermissions.contains(permission)) {
                out.add(new Violation(rule, "forbidden-permission",
                        "插件申请了禁止权限 " + permission));
            } else if (policy.dangerousPermissions.contains(permission)
                    && !p.confirmedPermissions.contains(permission)) {
                out.add(new Violation(rule, "unconfirmed-dangerous-permission",
                        "危险权限 " + permission + " 未经用户确认"));
            }
        }
        if (p.quotaBytes < 0L || p.quotaBytes > policy.maxPluginQuotaBytes) {
            out.add(new Violation(rule, "quota-exceeded",
                    "写入配额 " + p.quotaBytes + " 超过上限 " + policy.maxPluginQuotaBytes));
        }
    }

    // 7. 不拖垮渲染：插件 UI 渲染独立线程/帧预算，超预算降级跳过
    private static void checkRender(PluginDescriptor p, HostPolicy policy, List<Violation> out) {
        Rule rule = Rule.NO_RENDER_STALL;
        if (!p.rendersUi) {
            return;
        }
        if (!p.separateRenderThread) {
            out.add(new Violation(rule, "render-on-main-thread",
                    "插件 UI 必须在独立渲染线程绘制"));
        }
        if (p.renderFrameBudgetMs <= 0L || p.renderFrameBudgetMs > policy.maxFrameBudgetMs) {
            out.add(new Violation(rule, "frame-budget-invalid",
                    "插件帧预算 " + p.renderFrameBudgetMs + "ms 必须在 (0, " + policy.maxFrameBudgetMs + "] 内"));
        }
        if (!p.degradeWhenOverBudget) {
            out.add(new Violation(rule, "no-render-degrade",
                    "插件渲染超出预算时必须降级跳过，不能阻塞主界面"));
        }
    }

    // 8. 不阻断启动：加载失败/超时/循环依赖都自动跳过并继续
    private static void checkBoot(PluginDescriptor p, HostPolicy policy, List<Violation> out) {
        Rule rule = Rule.NO_BOOT_BLOCKING;
        if (p.loadOnMainThread) {
            out.add(new Violation(rule, "loads-on-main-thread",
                    "插件不能阻塞主线程加载"));
        }
        if (p.blockingCritical) {
            out.add(new Violation(rule, "blocking-critical-task",
                    "插件不能声明为阻断启动的关键任务；失败/超时必须跳过"));
        }
        Map<String, List<String>> graph = new HashMap<>(policy.pluginDependencies);
        graph.put(p.id, p.dependencies);
        if (isInDependencyCycle(p.id, graph)) {
            out.add(new Violation(rule, "dependency-cycle",
                    "插件依赖图中存在环，必须自动跳过"));
        }
    }

    // 9. 不污染沙箱：插件文件写入在独立目录，不与游戏沙箱共享可写路径
    private static void checkSandbox(PluginDescriptor p, HostPolicy policy, List<Violation> out) {
        Rule rule = Rule.NO_SANDBOX_POLLUTION;
        if (p.id == null || !p.id.matches("[A-Za-z0-9_][A-Za-z0-9_.-]*") || p.id.contains("..")) {
            out.add(new Violation(rule, "invalid-plugin-id",
                    "插件 id '" + p.id + "' 不是安全的目录名"));
            return;
        }
        Path pluginsRoot = normalizePath(policy.pluginsRoot);
        Path assignedDir = pluginsRoot.resolve(p.id).normalize();
        List<Path> gameRoots = new ArrayList<>();
        for (String root : policy.gameSandboxWritableRoots) {
            gameRoots.add(normalizePath(root));
        }
        for (String raw : p.writePaths) {
            if (raw == null || raw.trim().isEmpty()) {
                out.add(new Violation(rule, "empty-write-path", "插件声明了空的写入路径"));
                continue;
            }
            Path target;
            try {
                target = normalizePath(raw);
            } catch (RuntimeException e) {
                out.add(new Violation(rule, "invalid-write-path", "无法解析写入路径 '" + raw + "'"));
                continue;
            }
            if (!target.isAbsolute()) {
                target = assignedDir.resolve(target).normalize();
            }
            if (!target.startsWith(assignedDir)) {
                out.add(new Violation(rule, "write-outside-assigned-dir",
                        "写入路径 '" + raw + "' 逃出插件专属目录 " + assignedDir));
                continue;
            }
            for (Path gameRoot : gameRoots) {
                if (overlaps(target, gameRoot)) {
                    out.add(new Violation(rule, "game-sandbox-overlap",
                            "写入路径 '" + raw + "' 与游戏沙箱可写区 " + gameRoot + " 重叠"));
                }
            }
        }
    }

    // ------------------------------------------------------------------ helpers

    private static Path normalizePath(String raw) {
        String unix = raw.replace('\\', '/');
        return Paths.get(unix).normalize();
    }

    private static boolean overlaps(Path a, Path b) {
        return a.startsWith(b) || b.startsWith(a);
    }

    /** True when {@code start} is reachable from itself by following dependency edges. */
    static boolean isInDependencyCycle(String start, Map<String, List<String>> graph) {
        Set<String> visited = new HashSet<>();
        Deque<String> stack = new ArrayDeque<>();
        List<String> first = graph.get(start);
        if (first != null) {
            stack.addAll(first);
        }
        while (!stack.isEmpty()) {
            String current = stack.pop();
            if (current == null) {
                continue;
            }
            if (current.equals(start)) {
                return true;
            }
            if (visited.add(current)) {
                List<String> deps = graph.get(current);
                if (deps != null) {
                    stack.addAll(deps);
                }
            }
        }
        return false;
    }
}
