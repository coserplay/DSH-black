package com.dshblack.core.repair;

import java.nio.file.Path;
import java.util.ArrayList;
import java.util.Collections;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * Repair fabric R0–R8 (S10 / A9).
 *
 * <p>Pure Java (no android.* imports). The fabric runs an ordered list of {@link LevelPlan}s.
 * Each level consists of ordered {@link Step}s; a level is considered successful only when all
 * its steps return {@code true} and the {@link HealthProbe} then reports healthy. The first level
 * that restores health stops the chain; otherwise the fabric automatically escalates to the next
 * level (R0 → R1 → ... → R8). A failing step aborts the remaining steps of its level.</p>
 *
 * <p>Failure model:</p>
 * <ul>
 *   <li>Step returns {@code false} or throws a checked exception → {@link Outcome#FAILED},
 *       the level fails and the chain escalates to the next level.</li>
 *   <li>Step throws {@link ToolCrashException} (or any unchecked exception / {@link Error})
 *       → the repair tool itself crashed: escalation is abandoned and the chain switches to
 *       {@link RecoveryShell}: {@code :recovery} → minimal static page → {@link MinimalRestore}
 *       ({@code :minimal}, data-preserving overwrite reinstall) → external export.</li>
 *   <li>All levels exhausted without health → transcript ends with {@link Stage#FAILED} at R8.</li>
 * </ul>
 */
public final class RepairFabric {

    /** Repair levels R0–R8 in escalation order. */
    public enum Level {
        R0("重试/重启组件"),
        R1("清缓存"),
        R2("清插件"),
        R3("清游戏 prefix（不删存档）"),
        R4("修复引擎（重装官方最新）"),
        R5("修复系统配置（安全模式重置 UI/权限）"),
        R6("从快照恢复关键数据"),
        R7("数据保全覆盖重装"),
        R8("外部导出 + 引导重装");

        private final String description;

        Level(String description) {
            this.description = description;
        }

        public String code() {
            return name();
        }

        public String description() {
            return description;
        }

        public int index() {
            return ordinal();
        }

        /** Next level in the chain, or {@code null} after R8. */
        public Level next() {
            Level[] all = values();
            int nextOrdinal = ordinal() + 1;
            return nextOrdinal < all.length ? all[nextOrdinal] : null;
        }
    }

    /** Final stage reached by a repair run. */
    public enum Stage {
        /** A level restored health. */
        REPAIR,
        /** Entered the recovery shell after the repair tool crashed. */
        RECOVERY_SHELL,
        /** The minimal static page is shown (intermediate, never final). */
        STATIC_PAGE,
        /** Data-preserving overwrite reinstall restored the app. */
        MINIMAL_RESTORE,
        /** Data was exported externally and guided reinstall is offered. */
        EXTERNAL_EXPORT,
        /** Every option failed. */
        FAILED
    }

    /** Outcome of a single step / probe. */
    public enum Outcome {
        SUCCESS,
        FAILED,
        SKIPPED,
        TOOL_CRASH
    }

    /** One repair step; return {@code true} when it succeeded. */
    public interface Step {
        String name();

        boolean execute(RepairContext ctx) throws Exception;
    }

    /** Checks whether the system is healthy again. */
    public interface HealthProbe {
        boolean isHealthy(RepairContext ctx);
    }

    /** Monotonic millisecond clock, injectable for tests. */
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

    /** Thrown by a step when the repair tool itself crashed (not a normal repair failure). */
    public static final class ToolCrashException extends RuntimeException {
        private static final long serialVersionUID = 1L;

        public ToolCrashException(String message) {
            super(message);
        }

        public ToolCrashException(String message, Throwable cause) {
            super(message, cause);
        }
    }

    /** A level and its ordered steps. */
    public static final class LevelPlan {
        private final Level level;
        private final List<Step> steps;

        public LevelPlan(Level level, Step... steps) {
            this(level, steps == null ? Collections.<Step>emptyList() : java.util.Arrays.asList(steps));
        }

        public LevelPlan(Level level, List<Step> steps) {
            if (level == null) {
                throw new IllegalArgumentException("level must not be null");
            }
            this.level = level;
            this.steps = Collections.unmodifiableList(new ArrayList<>(steps == null ? Collections.<Step>emptyList() : steps));
        }

        public Level level() {
            return level;
        }

        public List<Step> steps() {
            return steps;
        }
    }

    /** Convenience factory for a step. */
    public interface StepBody {
        boolean run(RepairContext ctx) throws Exception;
    }

    public static Step step(final String name, final StepBody body) {
        if (name == null || name.isEmpty()) {
            throw new IllegalArgumentException("step name must not be empty");
        }
        if (body == null) {
            throw new IllegalArgumentException("step body must not be null");
        }
        return new Step() {
            @Override
            public String name() {
                return name;
            }

            @Override
            public boolean execute(RepairContext ctx) throws Exception {
                return body.run(ctx);
            }
        };
    }

    /** One transcript entry. */
    public static final class Entry {
        private final String stage;
        private final String step;
        private final Outcome outcome;
        private final long durationMs;
        private final String detail;

        public Entry(String stage, String step, Outcome outcome, long durationMs, String detail) {
            this.stage = stage;
            this.step = step;
            this.outcome = outcome;
            this.durationMs = durationMs;
            this.detail = detail == null ? "" : detail;
        }

        /** "R0".."R8" or a recovery stage name (RECOVERY_SHELL / STATIC_PAGE / ...). */
        public String stage() {
            return stage;
        }

        public String step() {
            return step;
        }

        public Outcome outcome() {
            return outcome;
        }

        public long durationMs() {
            return durationMs;
        }

        public String detail() {
            return detail;
        }

        public boolean succeeded() {
            return outcome == Outcome.SUCCESS;
        }

        @Override
        public String toString() {
            return stage + "/" + step + "=" + outcome
                    + (detail.isEmpty() ? "" : " (" + detail + ")");
        }
    }

    /** Mutable bag of attributes shared by steps of a run. */
    public static final class RepairContext {
        private final Path root;
        private final HealthProbe probe;
        private final Map<String, Object> attributes = new LinkedHashMap<>();

        public RepairContext(Path root, HealthProbe probe) {
            this.root = root;
            this.probe = probe;
        }

        public Path root() {
            return root;
        }

        public RepairContext put(String key, Object value) {
            attributes.put(key, value);
            return this;
        }

        public Object get(String key) {
            return attributes.get(key);
        }

        public boolean has(String key) {
            return attributes.containsKey(key);
        }

        /** Never throws: a crashing probe counts as "not healthy". */
        public boolean healthy() {
            if (probe == null) {
                return false;
            }
            try {
                return probe.isHealthy(this);
            } catch (RuntimeException e) {
                return false;
            }
        }
    }

    /** Complete result of {@link #run(List, RepairContext)}. */
    public static final class Transcript {
        private final List<Entry> entries;
        private final Stage finalStage;
        private final Level repairedAt;
        private final Level lastAttempted;
        private final boolean healthy;
        private final RecoveryShell.Result recovery;

        Transcript(List<Entry> entries, Stage finalStage, Level repairedAt, Level lastAttempted,
                   boolean healthy, RecoveryShell.Result recovery) {
            this.entries = Collections.unmodifiableList(new ArrayList<>(entries));
            this.finalStage = finalStage;
            this.repairedAt = repairedAt;
            this.lastAttempted = lastAttempted;
            this.healthy = healthy;
            this.recovery = recovery;
        }

        public List<Entry> entries() {
            return entries;
        }

        public Stage finalStage() {
            return finalStage;
        }

        /** Level that restored health, or {@code null} when the repair did not succeed. */
        public Level repairedAt() {
            return repairedAt;
        }

        /** Last level the fabric attempted (R8 when everything escalated). */
        public Level lastAttempted() {
            return lastAttempted;
        }

        public boolean healthy() {
            return healthy;
        }

        /** RecoveryShell result when the tool crashed, otherwise {@code null}. */
        public RecoveryShell.Result recovery() {
            return recovery;
        }

        public boolean repaired() {
            return finalStage == Stage.REPAIR && healthy;
        }

        public List<String> stagesSeen() {
            List<String> out = new ArrayList<>();
            for (Entry e : entries) {
                if (out.isEmpty() || !out.get(out.size() - 1).equals(e.stage())) {
                    out.add(e.stage());
                }
            }
            return out;
        }

        public List<Entry> entriesFor(String stage) {
            List<Entry> out = new ArrayList<>();
            for (Entry e : entries) {
                if (e.stage().equals(stage)) {
                    out.add(e);
                }
            }
            return out;
        }

        @Override
        public String toString() {
            return "Transcript{finalStage=" + finalStage + ", repairedAt=" + repairedAt
                    + ", lastAttempted=" + lastAttempted + ", healthy=" + healthy + ", entries=" + entries + "}";
        }
    }

    private final Clock clock;
    private final RecoveryShell recoveryShell;

    public RepairFabric() {
        this(new SystemClock(), null);
    }

    public RepairFabric(Clock clock, RecoveryShell recoveryShell) {
        if (clock == null) {
            throw new IllegalArgumentException("clock must not be null");
        }
        this.clock = clock;
        this.recoveryShell = recoveryShell;
    }

    /**
     * Runs the repair chain. Never throws for step failures; returns the full transcript.
     */
    public Transcript run(List<LevelPlan> plans, RepairContext ctx) {
        if (plans == null) {
            throw new IllegalArgumentException("plans must not be null");
        }
        if (ctx == null) {
            throw new IllegalArgumentException("ctx must not be null");
        }
        List<Entry> entries = new ArrayList<>();
        Level lastAttempted = null;
        for (LevelPlan plan : plans) {
            Level level = plan.level();
            lastAttempted = level;
            boolean levelOk = true;
            for (Step step : plan.steps()) {
                long t0 = clock.nowMs();
                try {
                    boolean ok = step.execute(ctx);
                    entries.add(new Entry(level.code(), step.name(), ok ? Outcome.SUCCESS : Outcome.FAILED,
                            Math.max(0L, clock.nowMs() - t0), ok ? "" : "step returned false"));
                    if (!ok) {
                        levelOk = false;
                        break;
                    }
                } catch (ToolCrashException e) {
                    entries.add(new Entry(level.code(), step.name(), Outcome.TOOL_CRASH,
                            Math.max(0L, clock.nowMs() - t0), describe(e)));
                    return enterRecoveryShell(ctx, entries, level, e);
                } catch (RuntimeException | Error e) {
                    // Unchecked failure inside a repair tool = the tool itself crashed.
                    entries.add(new Entry(level.code(), step.name(), Outcome.TOOL_CRASH,
                            Math.max(0L, clock.nowMs() - t0), describe(e)));
                    return enterRecoveryShell(ctx, entries, level, e);
                } catch (Exception e) {
                    // Checked failure = this level failed; escalate to the next level.
                    entries.add(new Entry(level.code(), step.name(), Outcome.FAILED,
                            Math.max(0L, clock.nowMs() - t0), describe(e)));
                    levelOk = false;
                    break;
                }
            }
            if (!levelOk) {
                continue; // automatic escalation to the next level
            }
            long t0 = clock.nowMs();
            boolean healthy = ctx.healthy();
            entries.add(new Entry(level.code(), "health-probe", healthy ? Outcome.SUCCESS : Outcome.FAILED,
                    Math.max(0L, clock.nowMs() - t0), healthy ? "healthy" : "still unhealthy, escalating"));
            if (healthy) {
                return new Transcript(entries, Stage.REPAIR, level, level, true, null);
            }
        }
        return new Transcript(entries, Stage.FAILED, null, lastAttempted, false, null);
    }

    private Transcript enterRecoveryShell(RepairContext ctx, List<Entry> entries, Level crashedAt, Throwable cause) {
        entries.add(new Entry("RECOVERY_SHELL", "enter-recovery-shell", Outcome.SUCCESS, 0L,
                "repair tool crashed at " + crashedAt.code() + ": " + describe(cause)));
        if (recoveryShell == null) {
            entries.add(new Entry("RECOVERY_SHELL", "unavailable", Outcome.FAILED, 0L,
                    "no RecoveryShell configured"));
            return new Transcript(entries, Stage.RECOVERY_SHELL, null, crashedAt, false, null);
        }
        RecoveryShell.Result result = recoveryShell.run(ctx);
        for (RecoveryShell.Event ev : result.events()) {
            entries.add(new Entry(ev.stage(), ev.step(), ev.ok() ? Outcome.SUCCESS : Outcome.FAILED,
                    ev.durationMs(), ev.detail()));
        }
        boolean healthy = result.outcome() == RecoveryShell.Outcome.RESTORED && ctx.healthy();
        return new Transcript(entries, result.finalStage(), null, crashedAt, healthy, result);
    }

    private static String describe(Throwable t) {
        String name = t.getClass().getSimpleName();
        String msg = t.getMessage();
        return (msg == null || msg.isEmpty()) ? name : name + ": " + msg;
    }
}
