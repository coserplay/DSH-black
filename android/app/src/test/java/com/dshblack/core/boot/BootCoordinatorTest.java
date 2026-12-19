package com.dshblack.core.boot;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertNotNull;
import static org.junit.Assert.assertNull;
import static org.junit.Assert.assertTrue;

import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.List;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicReference;

import org.junit.Test;

/** S10 acceptance: BootCoordinator single-instance guard, DAG, timeout, isolation, timings. */
public class BootCoordinatorTest {

    static final class FakeClock implements BootCoordinator.Clock {
        private long now = 1_000L;

        @Override
        public synchronized long nowMs() {
            return now;
        }

        synchronized void advance(long ms) {
            now += ms;
        }
    }

    private static BootCoordinator.TaskSpec task(String id, List<String> trace, FakeClock clock,
                                                 long cost, String... deps) {
        return BootCoordinator.TaskSpec.builder(id, ctx -> {
            trace.add(id);
            if (clock != null) {
                clock.advance(cost);
            }
        }).deps(deps).build();
    }

    @Test
    public void runsTasksInDependencyOrderAndRecordsTimings() {
        FakeClock clock = new FakeClock();
        List<String> trace = Collections.synchronizedList(new ArrayList<>());
        BootCoordinator coordinator = new BootCoordinator(clock, 2_500L, 1_000L);
        List<BootCoordinator.TaskSpec> specs = Arrays.asList(
                task("ui", trace, clock, 3, "db"),
                task("db", trace, clock, 7, "storage"),
                task("storage", trace, clock, 5));

        BootCoordinator.BootReport report = coordinator.boot(specs);

        assertTrue(report.started());
        assertFalse(report.duplicateInstance());
        assertEquals(Arrays.asList("storage", "db", "ui"), trace);
        assertTrue(report.succeeded("storage"));
        assertTrue(report.succeeded("db"));
        assertTrue(report.succeeded("ui"));
        assertEquals(BootCoordinator.TaskStatus.SUCCESS, report.statusOf("ui"));
        assertEquals(15L, report.firstFrameMs());
        assertTrue(report.firstFrameWithinBudget());
        assertEquals(15L, report.totalMs());
        assertEquals(3, report.loadedCount());
        assertEquals(0, report.failedCount());
        assertEquals(0, report.skippedCount());
        assertEquals(7L, report.resultOf("db").durationMs());
        assertEquals(1_000L + 5L + 7L, clock.nowMs() - 12L);
    }

    @Test
    public void failureIsIsolatedAndDependentsAreSkipped() {
        FakeClock clock = new FakeClock();
        List<String> trace = Collections.synchronizedList(new ArrayList<>());
        BootCoordinator coordinator = new BootCoordinator(clock, 2_500L, 1_000L);
        BootCoordinator.TaskSpec failing = BootCoordinator.TaskSpec.builder("plugin-bad", ctx -> {
            trace.add("plugin-bad");
            throw new IllegalStateException("boom");
        }).build();
        BootCoordinator.TaskSpec dependent = task("plugin-dependent", trace, clock, 1, "plugin-bad");
        BootCoordinator.TaskSpec independent = task("service", trace, clock, 2);

        BootCoordinator.BootReport report = coordinator.boot(Arrays.asList(failing, dependent, independent));

        assertTrue(report.started());
        assertEquals(BootCoordinator.TaskStatus.FAILED, report.statusOf("plugin-bad"));
        assertTrue(report.resultOf("plugin-bad").message().contains("boom"));
        assertEquals(BootCoordinator.TaskStatus.SKIPPED_DEPENDENCY, report.statusOf("plugin-dependent"));
        assertFalse(report.succeeded("plugin-dependent"));
        assertTrue(report.succeeded("service"));
        assertFalse(trace.contains("plugin-dependent"));
        assertEquals(1, report.failedCount());
        assertEquals(1, report.skippedCount());
        assertEquals(1, report.loadedCount());
    }

    @Test
    public void perTaskTimeoutIsEnforcedAndLaterTasksStillRun() {
        FakeClock clock = new FakeClock();
        BootCoordinator coordinator = new BootCoordinator(clock, 2_500L, 1_000L);
        BootCoordinator.TaskSpec slow = BootCoordinator.TaskSpec.builder("slow", ctx -> {
            Thread.sleep(5_000L);
        }).timeoutMs(80L).build();
        BootCoordinator.TaskSpec after = BootCoordinator.TaskSpec.builder("after", ctx -> { }).build();

        long start = System.nanoTime();
        BootCoordinator.BootReport report = coordinator.boot(Arrays.asList(slow, after));
        long elapsedMs = TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - start);

        assertEquals(BootCoordinator.TaskStatus.TIMEOUT, report.statusOf("slow"));
        assertTrue(report.resultOf("slow").message().contains("timeout"));
        assertTrue("boot must not wait for the hung task", elapsedMs < 3_000L);
        assertEquals(BootCoordinator.TaskStatus.SUCCESS, report.statusOf("after"));
        assertTrue(report.succeeded("after"));
        assertEquals(1, report.failedCount());
    }

    @Test
    public void startupBudgetDefersTasksPastBudget() {
        FakeClock clock = new FakeClock();
        List<String> trace = Collections.synchronizedList(new ArrayList<>());
        BootCoordinator coordinator = new BootCoordinator(clock, 100L, 1_000L);
        BootCoordinator.TaskSpec pre = task("pre", trace, clock, 120L);
        BootCoordinator.TaskSpec late = task("late", trace, clock, 10L);
        BootCoordinator.TaskSpec afterFrame = BootCoordinator.TaskSpec.afterFirstFrame("after-frame", ctx -> {
            trace.add("after-frame");
        });

        BootCoordinator.BootReport report = coordinator.boot(Arrays.asList(pre, late, afterFrame));

        assertEquals(BootCoordinator.TaskStatus.SUCCESS, report.statusOf("pre"));
        assertFalse(report.resultOf("pre").deferred());
        assertEquals(BootCoordinator.TaskStatus.SUCCESS, report.statusOf("late"));
        assertTrue("task past budget must be deferred, not dropped", report.resultOf("late").deferred());
        assertEquals(BootCoordinator.TaskStatus.SUCCESS, report.statusOf("after-frame"));
        assertEquals(120L, report.firstFrameMs());
        assertFalse(report.firstFrameWithinBudget());
        assertTrue(trace.contains("after-frame"));
        assertEquals(3, report.loadedCount());
    }

    @Test
    public void portReservationConflictIsReportedAndFailedTaskReleasesPorts() {
        FakeClock clock = new FakeClock();
        BootCoordinator coordinator = new BootCoordinator(clock, 2_500L, 1_000L);
        BootCoordinator.TaskSpec holder = BootCoordinator.TaskSpec.builder("gateway", ctx -> {
            assertTrue(ctx.reservePort(9_001));
        }).port(9_001).build();
        BootCoordinator.TaskSpec conflicting = BootCoordinator.TaskSpec.builder("plugin", ctx -> { })
                .port(9_001).build();
        BootCoordinator.TaskSpec failing = BootCoordinator.TaskSpec.builder("failing", ctx -> {
            assertTrue(ctx.reservePort(9_002));
            throw new IllegalStateException("crash after reserving");
        }).build();
        BootCoordinator.TaskSpec next = BootCoordinator.TaskSpec.builder("next", ctx -> {
            assertTrue("port must be released after failure", ctx.reservePort(9_002));
        }).build();

        BootCoordinator.BootReport report = coordinator.boot(Arrays.asList(holder, conflicting, failing, next));

        assertEquals(BootCoordinator.TaskStatus.SUCCESS, report.statusOf("gateway"));
        assertEquals(BootCoordinator.TaskStatus.PORT_CONFLICT, report.statusOf("plugin"));
        assertEquals(BootCoordinator.TaskStatus.FAILED, report.statusOf("failing"));
        assertEquals(BootCoordinator.TaskStatus.SUCCESS, report.statusOf("next"));
        assertEquals("gateway", report.portReservations().get(9_001));
        assertEquals("next", report.portReservations().get(9_002));
        assertFalse(report.violations().isEmpty());
        assertTrue(report.violations().get(0).startsWith("port-conflict:plugin:9001:held-by-gateway"));
    }

    @Test
    public void mutexGroupLetsOnlyOneSiblingWin() {
        FakeClock clock = new FakeClock();
        List<String> trace = Collections.synchronizedList(new ArrayList<>());
        BootCoordinator coordinator = new BootCoordinator(clock, 2_500L, 1_000L);
        BootCoordinator.TaskSpec first = BootCoordinator.TaskSpec.builder("plugin-a", ctx -> trace.add("plugin-a"))
                .mutexGroup("overlay").build();
        BootCoordinator.TaskSpec second = BootCoordinator.TaskSpec.builder("plugin-b", ctx -> trace.add("plugin-b"))
                .mutexGroup("overlay").build();

        BootCoordinator.BootReport report = coordinator.boot(Arrays.asList(first, second));

        assertEquals(BootCoordinator.TaskStatus.SUCCESS, report.statusOf("plugin-a"));
        assertEquals(BootCoordinator.TaskStatus.SKIPPED_MUTEX, report.statusOf("plugin-b"));
        assertEquals(Collections.singletonList("plugin-a"), trace);
    }

    @Test
    public void dependencyCycleAndMissingDependencyAreSkipped() {
        FakeClock clock = new FakeClock();
        List<String> trace = Collections.synchronizedList(new ArrayList<>());
        BootCoordinator coordinator = new BootCoordinator(clock, 2_500L, 1_000L);
        BootCoordinator.TaskSpec a = task("a", trace, clock, 1, "b");
        BootCoordinator.TaskSpec b = task("b", trace, clock, 1, "a");
        BootCoordinator.TaskSpec orphan = task("orphan", trace, clock, 1, "missing-dep");
        BootCoordinator.TaskSpec ok = task("ok", trace, clock, 1);

        BootCoordinator.BootReport report = coordinator.boot(Arrays.asList(a, b, orphan, ok));

        assertEquals(BootCoordinator.TaskStatus.SKIPPED_CYCLE, report.statusOf("a"));
        assertEquals(BootCoordinator.TaskStatus.SKIPPED_CYCLE, report.statusOf("b"));
        assertEquals(BootCoordinator.TaskStatus.INVALID_DEPENDENCY, report.statusOf("orphan"));
        assertEquals(BootCoordinator.TaskStatus.SUCCESS, report.statusOf("ok"));
        assertEquals(Collections.singletonList("ok"), trace);
        boolean cycle = false;
        boolean missing = false;
        for (String v : report.violations()) {
            if (v.startsWith("dependency-cycle:a")) {
                cycle = true;
            }
            if (v.startsWith("invalid-dependency:orphan")) {
                missing = true;
            }
        }
        assertTrue(cycle);
        assertTrue(missing);
    }

    @Test
    public void duplicateTaskIdsAreRejected() {
        FakeClock clock = new FakeClock();
        List<String> trace = Collections.synchronizedList(new ArrayList<>());
        BootCoordinator coordinator = new BootCoordinator(clock, 2_500L, 1_000L);
        BootCoordinator.TaskSpec first = task("dup", trace, clock, 1);
        BootCoordinator.TaskSpec second = task("dup", trace, clock, 1);

        BootCoordinator.BootReport report = coordinator.boot(Arrays.asList(first, second));

        assertEquals(Collections.singletonList("dup"), trace);
        assertEquals(1, report.loadedCount());
        assertEquals(BootCoordinator.TaskStatus.SUCCESS, report.statusOf("dup"));
        boolean duplicateRejected = false;
        for (BootCoordinator.TaskResult r : report.results()) {
            if ("dup".equals(r.id()) && r.status() == BootCoordinator.TaskStatus.REJECTED_DUPLICATE) {
                duplicateRejected = true;
            }
        }
        assertTrue("second registration must be rejected as duplicate", duplicateRejected);
        assertTrue(report.violations().contains("duplicate-task:dup"));
        assertEquals(1, report.skippedCount());
    }

    @Test
    public void singleInstanceGuardRejectsNestedBoot() {
        BootCoordinator coordinator = new BootCoordinator(new FakeClock(), 2_500L, 1_000L);
        AtomicReference<BootCoordinator.BootReport> nested = new AtomicReference<>();
        BootCoordinator.TaskSpec reentrant = BootCoordinator.TaskSpec.builder("reentrant", ctx -> {
            assertTrue(BootCoordinator.isBootInProgress());
            nested.set(new BootCoordinator(new FakeClock(), 2_500L, 1_000L)
                    .boot(Collections.<BootCoordinator.TaskSpec>emptyList()));
        }).build();

        BootCoordinator.BootReport outer = coordinator.boot(Collections.singletonList(reentrant));

        assertTrue(outer.started());
        assertFalse(BootCoordinator.isBootInProgress());
        assertNotNull(nested.get());
        assertTrue(nested.get().duplicateInstance());
        assertFalse(nested.get().started());
        assertEquals(0, nested.get().loadedCount());
    }

    @Test
    public void portGuardEnforcesOwnership() {
        BootCoordinator.PortGuard guard = new BootCoordinator.PortGuard();
        assertTrue(guard.reserve(8_080, "host"));
        assertTrue(guard.reserve(8_080, "host"));
        assertFalse(guard.reserve(8_080, "plugin"));
        assertTrue(guard.isReservedBy(8_080, "host"));
        assertFalse(guard.isReservedBy(8_080, "plugin"));
        assertEquals("host", guard.ownerOf(8_080));
        assertFalse(guard.release(8_080, "plugin"));
        assertTrue(guard.release(8_080, "host"));
        assertNull(guard.ownerOf(8_080));

        guard.reserve(8_081, "plugin");
        guard.reserve(8_082, "plugin");
        guard.reserve(8_083, "host");
        guard.releaseAll("plugin");
        assertNull(guard.ownerOf(8_081));
        assertNull(guard.ownerOf(8_082));
        assertEquals("host", guard.ownerOf(8_083));
        assertTrue(guard.snapshot().containsKey(8_083));
        assertEquals(1, guard.snapshot().size());
    }

    @Test
    public void postFirstFrameTaskMayRunAfterFirstFrameAndConcurrentBootTimeoutKeepsIsolation() throws Exception {
        // A task that ignores interruption must still not block the boot beyond its timeout.
        BootCoordinator coordinator = new BootCoordinator(new FakeClock(), 5_000L, 150L);
        CountDownLatch started = new CountDownLatch(1);
        BootCoordinator.TaskSpec stubborn = BootCoordinator.TaskSpec.builder("stubborn", ctx -> {
            started.countDown();
            long end = System.nanoTime() + TimeUnit.SECONDS.toNanos(2);
            while (System.nanoTime() < end) {
                try {
                    Thread.sleep(20L);
                } catch (InterruptedException ignored) {
                    // deliberately ignore interruption
                }
            }
        }).timeoutMs(150L).build();

        long t0 = System.nanoTime();
        BootCoordinator.BootReport report = coordinator.boot(Collections.singletonList(stubborn));
        long elapsedMs = TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - t0);

        assertTrue(started.await(0L, TimeUnit.MILLISECONDS) || started.getCount() == 0L);
        assertEquals(BootCoordinator.TaskStatus.TIMEOUT, report.statusOf("stubborn"));
        assertTrue(elapsedMs < 1_500L);
    }
}
