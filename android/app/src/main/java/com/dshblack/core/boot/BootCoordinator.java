package com.dshblack.core.boot;

import java.util.ArrayList;
import java.util.Collections;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.CopyOnWriteArrayList;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.ThreadFactory;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.TimeoutException;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicInteger;

/**
 * Application boot orchestrator (S10 / A8).
 *
 * <p>Pure Java (no android.* imports) so every rule is unit-testable on the JVM. The Android
 * layer only feeds real tasks into {@link #boot(List)}.</p>
 *
 * <p>Guarantees implemented here:</p>
 * <ul>
 *   <li><b>Single instance</b>: only one {@link #boot(List)} may run at a time; a concurrent call
 *       returns a duplicate report without executing any task.</li>
 *   <li><b>Startup budget</b>: pre-first-frame tasks are gated by the budget
 *       (default {@link #DEFAULT_BOOT_BUDGET_MS}). A task that would start after the budget is
 *       used up is deferred to the post-first-frame phase; a running pre-first-frame task is
 *       additionally capped by the remaining budget. The first frame is emitted as soon as the
 *       pre-first-frame phase ends, even if some critical tasks failed.</li>
 *   <li><b>Port reservation</b>: {@link PortGuard} is the single port allocation table. Tasks
 *       declare ports up front; a conflicting declaration marks the task {@code PORT_CONFLICT}.
 *       A task calling {@link BootContext#reservePort(int)} on a port held by somebody else is
 *       rejected and logged as a violation ({@code port-overreach}).</li>
 *   <li><b>Plugin DAG</b>: tasks declare dependencies; cycles are detected (Kahn) and the cyclic
 *       tasks are skipped; dependents of failed/skipped tasks are skipped as well.</li>
 *   <li><b>Mutex groups</b>: the first task of a group to succeed claims the group and later
 *       siblings are skipped ({@code SKIPPED_MUTEX}). A failed member does not claim the group,
 *       so a later sibling may still be attempted. Tasks always run sequentially, so two members
 *       of a group never overlap.</li>
 *   <li><b>Timeout &amp; isolation</b>: every task runs on its own daemon thread and is bounded by
 *       its timeout (default {@link #DEFAULT_TASK_TIMEOUT_MS}). On timeout the task is cancelled,
 *       marked {@code TIMEOUT} and boot continues. Task exceptions never escape {@link #boot}.</li>
 *   <li><b>After first frame</b>: tasks marked {@code postFirstFrame} run only after the first
 *       frame has been emitted, so slow / non-critical plugins cannot delay it.</li>
 *   <li><b>No blocking plugins</b>: a failed critical plugin does not prevent boot from
 *       completing; only its dependents are skipped.</li>
 * </ul>
 */
public final class BootCoordinator {

    /** Cumulative budget for producing the first frame. */
    public static final long DEFAULT_BOOT_BUDGET_MS = 2500L;

    /** Per-plugin load timeout. */
    public static final long DEFAULT_TASK_TIMEOUT_MS = 1000L;

    /** Process-wide single-instance guard. */
    private static final AtomicBoolean ACTIVE = new AtomicBoolean(false);

    private final Clock clock;
    private final long bootBudgetMs;
    private final long defaultTaskTimeoutMs;
    private final PortGuard portGuard = new PortGuard();

    public BootCoordinator() {
        this(new SystemClock(), DEFAULT_BOOT_BUDGET_MS, DEFAULT_TASK_TIMEOUT_MS);
    }

    public BootCoordinator(Clock clock, long bootBudgetMs, long defaultTaskTimeoutMs) {
        if (clock == null) {
            throw new IllegalArgumentException("clock must not be null");
        }
        if (bootBudgetMs <= 0L) {
            throw new IllegalArgumentException("bootBudgetMs must be > 0");
        }
        if (defaultTaskTimeoutMs <= 0L) {
            throw new IllegalArgumentException("defaultTaskTimeoutMs must be > 0");
        }
        this.clock = clock;
        this.bootBudgetMs = bootBudgetMs;
        this.defaultTaskTimeoutMs = defaultTaskTimeoutMs;
    }

    /** Shared port reservation table; survives across boots of this coordinator instance. */
    public PortGuard portGuard() {
        return portGuard;
    }

    public long bootBudgetMs() {
        return bootBudgetMs;
    }

    /** True while a boot is executing in this JVM. */
    public static boolean isBootInProgress() {
        return ACTIVE.get();
    }

    // ------------------------------------------------------------------ boot

    /**
     * Runs one boot. Never throws for task failures; returns a complete report.
     */
    public BootReport boot(List<TaskSpec> taskSpecs) {
        if (taskSpecs == null) {
            throw new IllegalArgumentException("taskSpecs must not be null");
        }
        if (!ACTIVE.compareAndSet(false, true)) {
            return BootReport.duplicate();
        }
        try {
            return runBoot(taskSpecs);
        } finally {
            ACTIVE.set(false);
        }
    }

    private BootReport runBoot(List<TaskSpec> taskSpecs) {
        final long startMs = clock.nowMs();
        final List<String> violations = new CopyOnWriteArrayList<>();
        final List<TaskResult> earlyResults = new ArrayList<>();

        // 1. Registration: keep the first occurrence of each id, reject duplicates.
        final List<TaskSpec> specs = new ArrayList<>();
        final Map<String, TaskSpec> byId = new LinkedHashMap<>();
        final Set<String> seenIds = new HashSet<>();
        final Set<String> duplicateNoted = new LinkedHashSet<>();
        for (TaskSpec spec : taskSpecs) {
            if (spec == null) {
                continue;
            }
            if (!seenIds.add(spec.id())) {
                if (duplicateNoted.add(spec.id())) {
                    earlyResults.add(new TaskResult(spec.id(), TaskStatus.REJECTED_DUPLICATE, false, 0L,
                            "duplicate task id"));
                    violations.add("duplicate-task:" + spec.id());
                }
                continue;
            }
            byId.put(spec.id(), spec);
            specs.add(spec);
        }

        // 2. Transitive invalidation: missing dependencies or dependencies on rejected ids.
        final Set<String> invalid = new LinkedHashSet<>();
        boolean changed = true;
        while (changed) {
            changed = false;
            for (TaskSpec spec : specs) {
                if (invalid.contains(spec.id())) {
                    continue;
                }
                for (String dep : spec.dependencies()) {
                    if (!byId.containsKey(dep) || invalid.contains(dep)) {
                        invalid.add(spec.id());
                        changed = true;
                        break;
                    }
                }
            }
        }
        for (TaskSpec spec : specs) {
            if (!invalid.contains(spec.id())) {
                continue;
            }
            String badDep = "";
            for (String dep : spec.dependencies()) {
                if (!byId.containsKey(dep)) {
                    badDep = dep + " (missing)";
                    break;
                }
                if (invalid.contains(dep)) {
                    badDep = dep + " (invalid)";
                    break;
                }
            }
            earlyResults.add(new TaskResult(spec.id(), TaskStatus.INVALID_DEPENDENCY, false, 0L,
                    "invalid dependency: " + badDep));
            violations.add("invalid-dependency:" + spec.id() + ":" + badDep);
        }

        // 3. Topological order (Kahn) with declaration-order tie breaking.
        final Set<String> valid = new LinkedHashSet<>();
        for (TaskSpec spec : specs) {
            if (!invalid.contains(spec.id())) {
                valid.add(spec.id());
            }
        }
        final Map<String, Integer> indegree = new LinkedHashMap<>();
        final Map<String, List<String>> dependents = new LinkedHashMap<>();
        for (TaskSpec spec : specs) {
            if (valid.contains(spec.id())) {
                indegree.put(spec.id(), 0);
                dependents.put(spec.id(), new ArrayList<>());
            }
        }
        for (TaskSpec spec : specs) {
            if (!valid.contains(spec.id())) {
                continue;
            }
            for (String dep : spec.dependencies()) {
                if (valid.contains(dep)) {
                    indegree.put(spec.id(), indegree.get(spec.id()) + 1);
                    dependents.get(dep).add(spec.id());
                }
            }
        }
        final List<String> order = new ArrayList<>();
        boolean progressed = true;
        while (progressed) {
            progressed = false;
            for (TaskSpec spec : specs) {
                if (!valid.contains(spec.id()) || order.contains(spec.id())) {
                    continue;
                }
                if (indegree.get(spec.id()) == 0) {
                    order.add(spec.id());
                    progressed = true;
                    for (String dependent : dependents.get(spec.id())) {
                        indegree.put(dependent, indegree.get(dependent) - 1);
                    }
                }
            }
        }
        for (TaskSpec spec : specs) {
            if (valid.contains(spec.id()) && !order.contains(spec.id())) {
                earlyResults.add(new TaskResult(spec.id(), TaskStatus.SKIPPED_CYCLE, false, 0L,
                        "dependency cycle detected; skipped"));
                violations.add("dependency-cycle:" + spec.id());
            }
        }
        final List<TaskSpec> ordered = new ArrayList<>();
        for (String id : order) {
            ordered.add(byId.get(id));
        }

        // 4. Execution.
        final List<TaskResult> results = new ArrayList<>();
        final Map<String, TaskStatus> statuses = new LinkedHashMap<>();
        final Set<String> claimedMutexGroups = new HashSet<>();
        final Set<String> phaseADone = new HashSet<>();
        final Set<String> deferredIds = new HashSet<>();
        final ExecutorService executor = Executors.newCachedThreadPool(new ThreadFactory() {
            private final AtomicInteger seq = new AtomicInteger();

            @Override
            public Thread newThread(Runnable r) {
                Thread t = new Thread(r, "dsh-boot-task-" + seq.incrementAndGet());
                t.setDaemon(true);
                return t;
            }
        });
        long firstFrameMs;
        boolean firstFrameWithinBudget;
        try {
            // Phase A: critical pre-first-frame tasks, gated by the startup budget.
            for (TaskSpec spec : ordered) {
                if (spec.postFirstFrame()) {
                    continue;
                }
                long elapsed = clock.nowMs() - startMs;
                long remaining = bootBudgetMs - elapsed;
                if (remaining <= 0L) {
                    deferredIds.add(spec.id());
                    continue;
                }
                long timeoutMs = effectiveTimeout(spec);
                long cappedTimeout = Math.min(timeoutMs, remaining);
                boolean capped = cappedTimeout < timeoutMs;
                TaskResult result = executeTask(spec, false, cappedTimeout, capped,
                        statuses, claimedMutexGroups, violations, executor);
                results.add(result);
                phaseADone.add(spec.id());
            }

            // First frame is emitted here, regardless of pre-frame task outcomes.
            firstFrameMs = clock.nowMs() - startMs;
            firstFrameWithinBudget = firstFrameMs <= bootBudgetMs;

            // Phase B: post-first-frame tasks + budget-deferred tasks, in topological order.
            for (TaskSpec spec : ordered) {
                if (phaseADone.contains(spec.id())) {
                    continue;
                }
                boolean deferred = deferredIds.contains(spec.id());
                TaskResult result = executeTask(spec, deferred, effectiveTimeout(spec), false,
                        statuses, claimedMutexGroups, violations, executor);
                results.add(result);
            }
        } finally {
            executor.shutdownNow();
        }

        long totalMs = clock.nowMs() - startMs;
        List<TaskResult> allResults = new ArrayList<>(results);
        allResults.addAll(earlyResults);
        return new BootReport(false, true, firstFrameMs, firstFrameWithinBudget, totalMs,
                allResults, new ArrayList<>(violations), portGuard.snapshot(), "boot completed");
    }

    private long effectiveTimeout(TaskSpec spec) {
        return spec.timeoutMs() > 0L ? spec.timeoutMs() : defaultTaskTimeoutMs;
    }

    private TaskResult executeTask(TaskSpec spec, boolean deferred, long timeoutMs, boolean budgetCapped,
                                   Map<String, TaskStatus> statuses, Set<String> claimedMutexGroups,
                                   List<String> violations, ExecutorService executor) {
        // Dependencies must have succeeded.
        for (String dep : spec.dependencies()) {
            TaskStatus depStatus = statuses.get(dep);
            if (depStatus != TaskStatus.SUCCESS) {
                statuses.put(spec.id(), TaskStatus.SKIPPED_DEPENDENCY);
                String reason = "dependency not satisfied: " + dep + " ("
                        + (depStatus == null ? "not run" : depStatus) + ")";
                return new TaskResult(spec.id(), TaskStatus.SKIPPED_DEPENDENCY, deferred, 0L, reason);
            }
        }

        // Mutex group already claimed by a successful sibling.
        String group = spec.mutexGroup();
        if (!group.isEmpty() && claimedMutexGroups.contains(group)) {
            statuses.put(spec.id(), TaskStatus.SKIPPED_MUTEX);
            return new TaskResult(spec.id(), TaskStatus.SKIPPED_MUTEX, deferred, 0L,
                    "mutex group already claimed: " + group);
        }

        // Declared ports must be free (or already ours).
        for (int port : spec.declaredPorts()) {
            if (!portGuard.reserve(port, spec.id())) {
                String holder = portGuard.ownerOf(port);
                String violation = "port-conflict:" + spec.id() + ":" + port + ":held-by-" + holder;
                violations.add(violation);
                statuses.put(spec.id(), TaskStatus.PORT_CONFLICT);
                return new TaskResult(spec.id(), TaskStatus.PORT_CONFLICT, deferred, 0L,
                        "port " + port + " already reserved by " + holder);
            }
        }

        final BootContext ctx = new BootContext(spec.id(), portGuard, violations);
        final long t0 = clock.nowMs();
        TaskStatus status;
        String message = "";
        Future<Void> future = executor.submit(() -> {
            spec.action().run(ctx);
            return null;
        });
        try {
            future.get(timeoutMs, TimeUnit.MILLISECONDS);
            status = TaskStatus.SUCCESS;
        } catch (TimeoutException e) {
            future.cancel(true);
            status = TaskStatus.TIMEOUT;
            message = "timeout after " + timeoutMs + "ms" + (budgetCapped ? " (boot budget cap)" : "");
        } catch (ExecutionException e) {
            Throwable cause = e.getCause() != null ? e.getCause() : e;
            status = TaskStatus.FAILED;
            message = describe(cause);
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            future.cancel(true);
            status = TaskStatus.FAILED;
            message = "interrupted while waiting for task";
        } catch (RuntimeException e) {
            future.cancel(true);
            status = TaskStatus.FAILED;
            message = describe(e);
        }
        long durationMs = Math.max(0L, clock.nowMs() - t0);
        statuses.put(spec.id(), status);

        if (status == TaskStatus.SUCCESS) {
            if (!group.isEmpty()) {
                claimedMutexGroups.add(group);
            }
        } else {
            // A failed/timed-out task releases its ports and does not claim its mutex group.
            portGuard.releaseAll(spec.id());
        }
        return new TaskResult(spec.id(), status, deferred, durationMs, message);
    }

    private static String describe(Throwable t) {
        String name = t.getClass().getSimpleName();
        String msg = t.getMessage();
        return (msg == null || msg.isEmpty()) ? name : name + ": " + msg;
    }

    // ------------------------------------------------------------------ supporting types

    /** Monotonic millisecond clock; injectable for deterministic tests. */
    public interface Clock {
        long nowMs();
    }

    /** Default clock based on {@link System#nanoTime()}. */
    public static final class SystemClock implements Clock {
        @Override
        public long nowMs() {
            return System.nanoTime() / 1_000_000L;
        }
    }

    /** Work executed by a boot task. May throw; the coordinator isolates it. */
    public interface BootAction {
        void run(BootContext ctx) throws Exception;
    }

    /** Port reservation table: unified allocation, no self-binding. */
    public static final class PortGuard {
        private final Map<Integer, String> ownersByPort = new LinkedHashMap<>();

        /**
         * Reserves {@code port} for {@code owner}. Returns {@code true} when the port is now owned
         * by {@code owner} (including when it was already owned by the same owner). Returns
         * {@code false} when another owner holds it.
         */
        public synchronized boolean reserve(int port, String owner) {
            if (owner == null || owner.isEmpty()) {
                throw new IllegalArgumentException("owner must not be empty");
            }
            if (port < 1 || port > 65535) {
                throw new IllegalArgumentException("port out of range: " + port);
            }
            String existing = ownersByPort.get(port);
            if (existing == null) {
                ownersByPort.put(port, owner);
                return true;
            }
            return existing.equals(owner);
        }

        /** Releases {@code port} only if it is owned by {@code owner}. */
        public synchronized boolean release(int port, String owner) {
            String existing = ownersByPort.get(port);
            if (existing != null && existing.equals(owner)) {
                ownersByPort.remove(port);
                return true;
            }
            return false;
        }

        /** Releases every port owned by {@code owner}. */
        public synchronized void releaseAll(String owner) {
            if (owner == null) {
                return;
            }
            ownersByPort.values().removeIf(owner::equals);
        }

        public synchronized String ownerOf(int port) {
            return ownersByPort.get(port);
        }

        public synchronized boolean isReservedBy(int port, String owner) {
            return owner != null && owner.equals(ownersByPort.get(port));
        }

        public synchronized Map<Integer, String> snapshot() {
            return Collections.unmodifiableMap(new LinkedHashMap<>(ownersByPort));
        }
    }

    /** Context handed to a running task; the only way a plugin may touch ports. */
    public static final class BootContext {
        private final String taskId;
        private final PortGuard portGuard;
        private final List<String> violations;

        BootContext(String taskId, PortGuard portGuard, List<String> violations) {
            this.taskId = taskId;
            this.portGuard = portGuard;
            this.violations = violations;
        }

        public String taskId() {
            return taskId;
        }

        /**
         * Reserves a port for this task. Overreaching on a port held by somebody else is rejected
         * and logged as {@code port-overreach:<task>:<port>:held-by-<owner>}.
         */
        public boolean reservePort(int port) {
            if (portGuard.reserve(port, taskId)) {
                return true;
            }
            String holder = portGuard.ownerOf(port);
            violations.add("port-overreach:" + taskId + ":" + port + ":held-by-" + holder);
            return false;
        }

        /** Releases a port owned by this task. */
        public boolean releasePort(int port) {
            return portGuard.release(port, taskId);
        }

        /** Read-only snapshot of the reservation table. */
        public Map<Integer, String> portSnapshot() {
            return portGuard.snapshot();
        }
    }

    /** Status of one boot task. */
    public enum TaskStatus {
        SUCCESS,
        FAILED,
        TIMEOUT,
        SKIPPED_DEPENDENCY,
        SKIPPED_MUTEX,
        PORT_CONFLICT,
        SKIPPED_CYCLE,
        INVALID_DEPENDENCY,
        REJECTED_DUPLICATE
    }

    /** Declaration of one boot task (plugin load, service start, ...). */
    public static final class TaskSpec {
        private final String id;
        private final List<String> dependencies;
        private final String mutexGroup;
        private final boolean postFirstFrame;
        private final long timeoutMs;
        private final List<Integer> declaredPorts;
        private final BootAction action;

        private TaskSpec(Builder b) {
            if (b.id == null || b.id.isEmpty()) {
                throw new IllegalArgumentException("task id must not be empty");
            }
            if (b.action == null) {
                throw new IllegalArgumentException("action must not be null for " + b.id);
            }
            if (b.timeoutMs < 0L) {
                throw new IllegalArgumentException("timeoutMs must be >= 0 (0 = coordinator default)");
            }
            this.id = b.id;
            this.action = b.action;
            this.dependencies = Collections.unmodifiableList(new ArrayList<>(b.deps));
            this.mutexGroup = b.mutexGroup == null ? "" : b.mutexGroup;
            this.postFirstFrame = b.postFirstFrame;
            this.timeoutMs = b.timeoutMs;
            this.declaredPorts = Collections.unmodifiableList(new ArrayList<>(b.ports));
        }

        public String id() {
            return id;
        }

        public List<String> dependencies() {
            return dependencies;
        }

        /** Empty string when the task is not part of a mutex group. */
        public String mutexGroup() {
            return mutexGroup;
        }

        /** Non-critical plugins set this to true: they load only after the first frame. */
        public boolean postFirstFrame() {
            return postFirstFrame;
        }

        /** 0 means: use the coordinator default (1000 ms). */
        public long timeoutMs() {
            return timeoutMs;
        }

        public List<Integer> declaredPorts() {
            return declaredPorts;
        }

        public BootAction action() {
            return action;
        }

        public static Builder builder(String id, BootAction action) {
            return new Builder(id, action);
        }

        public static TaskSpec critical(String id, BootAction action) {
            return new Builder(id, action).build();
        }

        public static TaskSpec afterFirstFrame(String id, BootAction action) {
            return new Builder(id, action).postFirstFrame(true).build();
        }

        public static final class Builder {
            private final String id;
            private final BootAction action;
            private final List<String> deps = new ArrayList<>();
            private final List<Integer> ports = new ArrayList<>();
            private String mutexGroup = "";
            private boolean postFirstFrame = false;
            private long timeoutMs = 0L;

            private Builder(String id, BootAction action) {
                this.id = id;
                this.action = action;
            }

            public Builder deps(String... ids) {
                if (ids != null) {
                    for (String id : ids) {
                        if (id != null) {
                            deps.add(id);
                        }
                    }
                }
                return this;
            }

            public Builder mutexGroup(String group) {
                this.mutexGroup = group;
                return this;
            }

            public Builder postFirstFrame(boolean value) {
                this.postFirstFrame = value;
                return this;
            }

            public Builder timeoutMs(long value) {
                this.timeoutMs = value;
                return this;
            }

            public Builder port(int port) {
                ports.add(port);
                return this;
            }

            public TaskSpec build() {
                return new TaskSpec(this);
            }
        }
    }

    /** Outcome of one task. */
    public static final class TaskResult {
        private final String id;
        private final TaskStatus status;
        private final boolean deferred;
        private final long durationMs;
        private final String message;

        TaskResult(String id, TaskStatus status, boolean deferred, long durationMs, String message) {
            this.id = id;
            this.status = status;
            this.deferred = deferred;
            this.durationMs = durationMs;
            this.message = message == null ? "" : message;
        }

        public String id() {
            return id;
        }

        public TaskStatus status() {
            return status;
        }

        /** True when the task was pushed past the first frame because of the boot budget. */
        public boolean deferred() {
            return deferred;
        }

        public long durationMs() {
            return durationMs;
        }

        public String message() {
            return message;
        }

        public boolean succeeded() {
            return status == TaskStatus.SUCCESS;
        }

        @Override
        public String toString() {
            return "TaskResult{" + id + "=" + status + (deferred ? ",deferred" : "")
                    + ", " + durationMs + "ms" + (message.isEmpty() ? "" : ", '" + message + "'") + "}";
        }
    }

    /** Complete boot report. */
    public static final class BootReport {
        private final boolean duplicateInstance;
        private final boolean started;
        private final long firstFrameMs;
        private final boolean firstFrameWithinBudget;
        private final long totalMs;
        private final List<TaskResult> results;
        private final List<String> violations;
        private final Map<Integer, String> portReservations;
        private final String message;

        BootReport(boolean duplicateInstance, boolean started, long firstFrameMs, boolean firstFrameWithinBudget,
                   long totalMs, List<TaskResult> results, List<String> violations,
                   Map<Integer, String> portReservations, String message) {
            this.duplicateInstance = duplicateInstance;
            this.started = started;
            this.firstFrameMs = firstFrameMs;
            this.firstFrameWithinBudget = firstFrameWithinBudget;
            this.totalMs = totalMs;
            this.results = Collections.unmodifiableList(new ArrayList<>(results));
            this.violations = Collections.unmodifiableList(new ArrayList<>(violations));
            this.portReservations = Collections.unmodifiableMap(new LinkedHashMap<>(portReservations));
            this.message = message;
        }

        static BootReport duplicate() {
            return new BootReport(true, false, 0L, false, 0L, new ArrayList<>(), new ArrayList<>(),
                    new LinkedHashMap<>(), "boot rejected: another boot is already in progress");
        }

        public boolean duplicateInstance() {
            return duplicateInstance;
        }

        public boolean started() {
            return started;
        }

        public long firstFrameMs() {
            return firstFrameMs;
        }

        public boolean firstFrameWithinBudget() {
            return firstFrameWithinBudget;
        }

        public long totalMs() {
            return totalMs;
        }

        /** Task results in execution order, followed by registration-time rejections. */
        public List<TaskResult> results() {
            return results;
        }

        public List<String> violations() {
            return violations;
        }

        public Map<Integer, String> portReservations() {
            return portReservations;
        }

        public String message() {
            return message;
        }

        /** First result for {@code id}, or {@code null}. */
        public TaskResult resultOf(String id) {
            for (TaskResult r : results) {
                if (r.id().equals(id)) {
                    return r;
                }
            }
            return null;
        }

        public TaskStatus statusOf(String id) {
            TaskResult r = resultOf(id);
            return r == null ? null : r.status();
        }

        public boolean succeeded(String id) {
            TaskResult r = resultOf(id);
            return r != null && r.succeeded();
        }

        public int loadedCount() {
            int n = 0;
            for (TaskResult r : results) {
                if (r.status() == TaskStatus.SUCCESS) {
                    n++;
                }
            }
            return n;
        }

        public int failedCount() {
            int n = 0;
            for (TaskResult r : results) {
                if (r.status() == TaskStatus.FAILED || r.status() == TaskStatus.TIMEOUT) {
                    n++;
                }
            }
            return n;
        }

        public int skippedCount() {
            int n = 0;
            for (TaskResult r : results) {
                switch (r.status()) {
                    case SKIPPED_DEPENDENCY:
                    case SKIPPED_MUTEX:
                    case SKIPPED_CYCLE:
                    case INVALID_DEPENDENCY:
                    case REJECTED_DUPLICATE:
                    case PORT_CONFLICT:
                        n++;
                        break;
                    default:
                        break;
                }
            }
            return n;
        }

        @Override
        public String toString() {
            return "BootReport{duplicate=" + duplicateInstance + ", started=" + started
                    + ", firstFrameMs=" + firstFrameMs + ", withinBudget=" + firstFrameWithinBudget
                    + ", totalMs=" + totalMs + ", results=" + results
                    + ", violations=" + violations + ", ports=" + portReservations + "}";
        }
    }
}
