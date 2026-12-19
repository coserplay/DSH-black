package com.dshblack.core.repair;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertNotNull;
import static org.junit.Assert.assertNull;
import static org.junit.Assert.assertTrue;
import static org.junit.Assert.fail;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.List;
import java.util.concurrent.atomic.AtomicBoolean;

import org.junit.After;
import org.junit.Before;
import org.junit.Test;

import com.dshblack.core.TestFiles;

/** S10 acceptance A9/A13: R0–R8 repairs run in order, stop at first healthy level, escalate, crash into recovery shell. */
public class RepairFabricTest {

    static final class TickClock implements RepairFabric.Clock {
        private long now = 1_000L;

        @Override
        public synchronized long nowMs() {
            long v = now;
            now += 5L;
            return v;
        }
    }

    private Path tmp;

    @Before
    public void setUp() throws IOException {
        tmp = Files.createTempDirectory("dsh-repair-test");
    }

    @After
    public void tearDown() {
        TestFiles.deleteRecursively(tmp);
    }

    @Test
    public void runsLevelsInOrderAndStopsAtFirstHealthyLevel() {
        List<String> ran = new ArrayList<>();
        RepairFabric.RepairContext ctx = new RepairFabric.RepairContext(tmp,
                c -> Boolean.TRUE.equals(c.get("fixed")));
        RepairFabric.LevelPlan r0 = new RepairFabric.LevelPlan(RepairFabric.Level.R0,
                RepairFabric.step("clean-cache", c -> {
                    ran.add("clean-cache");
                    return true;
                }));
        RepairFabric.LevelPlan r1 = new RepairFabric.LevelPlan(RepairFabric.Level.R1,
                RepairFabric.step("reset-prefs", c -> {
                    ran.add("reset-prefs");
                    return true;
                }),
                RepairFabric.step("rebuild-index", c -> {
                    ran.add("rebuild-index");
                    c.put("fixed", Boolean.TRUE);
                    return true;
                }));
        RepairFabric.LevelPlan r2 = new RepairFabric.LevelPlan(RepairFabric.Level.R2,
                RepairFabric.step("reinstall", c -> {
                    ran.add("reinstall");
                    return true;
                }));

        RepairFabric.Transcript t = new RepairFabric(new TickClock(), null)
                .run(Arrays.asList(r0, r1, r2), ctx);

        assertEquals(Arrays.asList("clean-cache", "reset-prefs", "rebuild-index"), ran);
        assertTrue(t.healthy());
        assertTrue(t.repaired());
        assertEquals(RepairFabric.Stage.REPAIR, t.finalStage());
        assertEquals(RepairFabric.Level.R1, t.repairedAt());
        assertEquals(RepairFabric.Level.R1, t.lastAttempted());
        assertNull(t.recovery());
        assertEquals(5, t.entries().size());
        assertEquals(2, t.entriesFor("R0").size());
        assertEquals(3, t.entriesFor("R1").size());
        assertEquals(RepairFabric.Outcome.SUCCESS, t.entriesFor("R0").get(0).outcome());
        assertEquals(RepairFabric.Outcome.FAILED, t.entriesFor("R0").get(1).outcome());
        assertEquals("health-probe", t.entriesFor("R1").get(2).step());
        assertEquals(RepairFabric.Outcome.SUCCESS, t.entriesFor("R1").get(2).outcome());
        assertTrue(t.entriesFor("R1").get(0).durationMs() >= 0L);
        assertTrue(t.stagesSeen().contains("R0"));
        assertTrue(t.stagesSeen().contains("R1"));
        assertEquals(9, RepairFabric.Level.values().length);
        for (int i = 0; i < 9; i++) {
            RepairFabric.Level level = RepairFabric.Level.values()[i];
            assertEquals(i, level.index());
            assertEquals("R" + i, level.code());
            assertTrue(level.description().length() > 0);
        }
        assertEquals(RepairFabric.Level.R1, RepairFabric.Level.R0.next());
        assertNull(RepairFabric.Level.R8.next());
    }

    @Test
    public void failedStepAbortsLevelAndEscalatesToNextLevel() {
        List<String> ran = new ArrayList<>();
        RepairFabric.RepairContext ctx = new RepairFabric.RepairContext(tmp, c -> false);
        RepairFabric.LevelPlan r0 = new RepairFabric.LevelPlan(RepairFabric.Level.R0,
                RepairFabric.step("a", c -> {
                    ran.add("a");
                    return true;
                }),
                RepairFabric.step("b-returns-false", c -> {
                    ran.add("b");
                    return false;
                }),
                RepairFabric.step("c-after-failure", c -> {
                    ran.add("c");
                    return true;
                }));
        RepairFabric.LevelPlan r1 = new RepairFabric.LevelPlan(RepairFabric.Level.R1,
                RepairFabric.step("d-throws-checked", c -> {
                    ran.add("d");
                    throw new IOException("disk-full");
                }),
                RepairFabric.step("e-after-exception", c -> {
                    ran.add("e");
                    return true;
                }));
        RepairFabric.LevelPlan r2 = new RepairFabric.LevelPlan(RepairFabric.Level.R2,
                RepairFabric.step("f", c -> {
                    ran.add("f");
                    return false;
                }));

        RepairFabric.Transcript t = new RepairFabric(new TickClock(), null)
                .run(Arrays.asList(r0, r1, r2), ctx);

        assertEquals(Arrays.asList("a", "b", "d", "f"), ran);
        assertFalse(t.healthy());
        assertFalse(t.repaired());
        assertEquals(RepairFabric.Stage.FAILED, t.finalStage());
        assertNull(t.repairedAt());
        assertEquals(RepairFabric.Level.R2, t.lastAttempted());
        assertNull(t.recovery());

        RepairFabric.Entry b = find(t, "R0", "b-returns-false");
        assertEquals(RepairFabric.Outcome.FAILED, b.outcome());
        assertTrue(b.detail().contains("false"));
        RepairFabric.Entry d = find(t, "R1", "d-throws-checked");
        assertEquals(RepairFabric.Outcome.FAILED, d.outcome());
        assertTrue(d.detail().contains("disk-full"));
        RepairFabric.Entry fEntry = find(t, "R2", "f");
        assertEquals(RepairFabric.Outcome.FAILED, fEntry.outcome());
        for (RepairFabric.Entry e : t.entries()) {
            assertFalse("c".equals(e.step()));
            assertFalse("e".equals(e.step()));
        }
    }

    @Test
    public void emptyOrExhaustedPlanReturnsFailedTranscript() {
        RepairFabric fabric = new RepairFabric(new TickClock(), null);
        RepairFabric.RepairContext ctx = new RepairFabric.RepairContext(tmp, c -> false);

        RepairFabric.Transcript empty = fabric.run(Collections.<RepairFabric.LevelPlan>emptyList(), ctx);
        assertEquals(RepairFabric.Stage.FAILED, empty.finalStage());
        assertNull(empty.lastAttempted());
        assertFalse(empty.healthy());
        assertTrue(empty.entries().isEmpty());

        List<RepairFabric.LevelPlan> all = new ArrayList<>();
        for (RepairFabric.Level level : RepairFabric.Level.values()) {
            all.add(new RepairFabric.LevelPlan(level, RepairFabric.step("try-" + level.code(), c -> true)));
        }
        RepairFabric.Transcript exhausted = fabric.run(all, ctx);
        assertEquals(RepairFabric.Stage.FAILED, exhausted.finalStage());
        assertEquals(RepairFabric.Level.R8, exhausted.lastAttempted());
        assertNull(exhausted.repairedAt());
        assertEquals(18, exhausted.entries().size());
        assertEquals(8, RepairFabric.Level.R8.index());
    }

    @Test
    public void customStepImplementationIsExecuted() {
        final AtomicBoolean called = new AtomicBoolean(false);
        RepairFabric.Step custom = new RepairFabric.Step() {
            @Override
            public String name() {
                return "custom-step";
            }

            @Override
            public boolean execute(RepairFabric.RepairContext ctx) {
                called.set(true);
                return true;
            }
        };
        RepairFabric.Transcript t = new RepairFabric(new TickClock(), null).run(
                Collections.singletonList(new RepairFabric.LevelPlan(RepairFabric.Level.R0, custom)),
                new RepairFabric.RepairContext(tmp, c -> true));
        assertTrue(called.get());
        assertTrue(t.repaired());
        assertEquals(2, t.entries().size());
        assertEquals("custom-step", t.entries().get(0).step());
    }

    @Test
    public void repairToolCrashEntersRecoveryShellAndRestoresData() throws IOException {
        Path app = tmp.resolve("app");
        Path payload = tmp.resolve("payload");
        Path staging = tmp.resolve("staging");
        Path export = tmp.resolve("export");
        TestFiles.write(app.resolve("data/keep.txt"), "precious");
        TestFiles.write(app.resolve("version.txt"), "old");
        TestFiles.write(payload.resolve("version.txt"), "new");
        TestFiles.write(payload.resolve("bin/app.bin"), "binary");

        MinimalRestore restore = new MinimalRestore(MinimalRestore.Config
                .builder(app, payload, staging)
                .preserve("data/keep.txt")
                .build());
        RecoveryShell shell = new RecoveryShell(restore, export, new TickClock(),
                Collections.singletonList("data"));
        RepairFabric fabric = new RepairFabric(new TickClock(), shell);
        RepairFabric.RepairContext ctx = new RepairFabric.RepairContext(app, c -> true);

        RepairFabric.LevelPlan r0 = new RepairFabric.LevelPlan(RepairFabric.Level.R0,
                RepairFabric.step("before-crash", c -> true),
                RepairFabric.step("crash-tool", c -> {
                    throw new RepairFabric.ToolCrashException("tool bug");
                }),
                RepairFabric.step("never-reached", c -> true));
        RepairFabric.LevelPlan r1 = new RepairFabric.LevelPlan(RepairFabric.Level.R1,
                RepairFabric.step("next-level", c -> true));

        RepairFabric.Transcript t = fabric.run(Arrays.asList(r0, r1), ctx);

        assertEquals(RepairFabric.Stage.MINIMAL_RESTORE, t.finalStage());
        assertEquals(RepairFabric.Level.R0, t.lastAttempted());
        assertTrue(t.healthy());
        assertFalse(t.repaired());
        assertNull(t.repairedAt());
        assertNotNull(t.recovery());

        RecoveryShell.Result result = t.recovery();
        assertEquals(RecoveryShell.Outcome.RESTORED, result.outcome());
        assertEquals(RecoveryShell.Mode.MINIMAL, result.finalMode());
        assertTrue(result.staticPageShown());
        assertTrue(result.minimalRestoreOk());
        assertEquals(RepairFabric.Stage.MINIMAL_RESTORE, result.finalStage());
        assertNotNull(result.page());
        assertFalse(result.page().usesCompose());
        assertFalse(result.page().usesWebView());
        assertFalse(result.page().usesGpu());
        assertTrue(result.page().renderText().contains("恢复壳"));

        boolean sawCrashEntry = false;
        boolean sawStaticPage = false;
        boolean sawRestore = false;
        for (RepairFabric.Entry e : t.entries()) {
            if (RepairFabric.Outcome.TOOL_CRASH == e.outcome() && "crash-tool".equals(e.step())) {
                sawCrashEntry = true;
                assertTrue(e.detail().contains("tool bug"));
            }
            if ("render-static-page".equals(e.step())) {
                sawStaticPage = true;
            }
            if ("overwrite-reinstall-preserve-data".equals(e.step())) {
                sawRestore = true;
            }
            assertFalse("never-reached".equals(e.step()));
            assertFalse("next-level".equals(e.step()));
        }
        assertTrue(sawCrashEntry);
        assertTrue(sawStaticPage);
        assertTrue(sawRestore);

        assertEquals("new", TestFiles.read(app.resolve("version.txt")));
        assertEquals("binary", TestFiles.read(app.resolve("bin/app.bin")));
        assertEquals("precious", TestFiles.read(app.resolve("data/keep.txt")));
    }

    @Test
    public void recoveryShellExportsPreservedDataWhenMinimalRestoreFails() throws IOException {
        Path app = tmp.resolve("app");
        Path missingPayload = tmp.resolve("no-such-payload");
        Path staging = tmp.resolve("staging");
        Path export = tmp.resolve("export");
        TestFiles.write(app.resolve("data/keep.txt"), "precious");
        TestFiles.write(app.resolve("credentials/token.txt"), "secret");

        MinimalRestore restore = new MinimalRestore(MinimalRestore.Config
                .builder(app, missingPayload, staging)
                .preserve("data/keep.txt")
                .build());
        RecoveryShell shell = new RecoveryShell(restore, export, new TickClock(),
                Collections.singletonList("data"));
        RepairFabric fabric = new RepairFabric(new TickClock(), shell);
        RepairFabric.RepairContext ctx = new RepairFabric.RepairContext(app, c -> true);

        RepairFabric.LevelPlan r0 = new RepairFabric.LevelPlan(RepairFabric.Level.R0,
                RepairFabric.step("crash-tool", c -> {
                    throw new RuntimeException("unchecked crash is a tool crash");
                }));

        RepairFabric.Transcript t = fabric.run(Collections.singletonList(r0), ctx);

        assertEquals(RepairFabric.Stage.EXTERNAL_EXPORT, t.finalStage());
        assertFalse(t.healthy());
        assertNotNull(t.recovery());
        RecoveryShell.Result result = t.recovery();
        assertEquals(RecoveryShell.Outcome.EXPORTED, result.outcome());
        assertFalse(result.minimalRestoreOk());
        assertTrue(result.staticPageShown());
        assertFalse(result.exportedFiles().isEmpty());
        assertEquals("data/keep.txt", result.exportedFiles().get(0));
        assertEquals("precious", TestFiles.read(export.resolve("data/keep.txt")));
        assertTrue(TestFiles.read(export.resolve("export_manifest.txt")).contains("file=data/keep.txt"));
        assertEquals("precious", TestFiles.read(app.resolve("data/keep.txt")));
    }

    @Test
    public void toolCrashWithoutRecoveryShellRecordsRecoveryShellStage() {
        RepairFabric fabric = new RepairFabric(new TickClock(), null);
        RepairFabric.RepairContext ctx = new RepairFabric.RepairContext(tmp, c -> true);
        RepairFabric.Transcript t = fabric.run(Collections.singletonList(
                new RepairFabric.LevelPlan(RepairFabric.Level.R0,
                        RepairFabric.step("crash-tool", c -> {
                            throw new RepairFabric.ToolCrashException("boom");
                        }))), ctx);

        assertEquals(RepairFabric.Stage.RECOVERY_SHELL, t.finalStage());
        assertNull(t.recovery());
        assertFalse(t.healthy());
        assertEquals(RepairFabric.Level.R0, t.lastAttempted());
        boolean sawUnavailable = false;
        for (RepairFabric.Entry e : t.entries()) {
            if ("unavailable".equals(e.step())) {
                sawUnavailable = true;
            }
        }
        assertTrue(sawUnavailable);
    }

    @Test
    public void invalidArgumentsAreRejected() {
        RepairFabric fabric = new RepairFabric(new TickClock(), null);
        RepairFabric.RepairContext ctx = new RepairFabric.RepairContext(tmp, c -> true);
        try {
            fabric.run(null, ctx);
            fail("expected IllegalArgumentException");
        } catch (IllegalArgumentException expected) {
            // ok
        }
        try {
            fabric.run(Collections.<RepairFabric.LevelPlan>emptyList(), null);
            fail("expected IllegalArgumentException");
        } catch (IllegalArgumentException expected) {
            // ok
        }
    }

    private static RepairFabric.Entry find(RepairFabric.Transcript t, String stage, String stepName) {
        for (RepairFabric.Entry e : t.entries()) {
            if (stage.equals(e.stage()) && stepName.equals(e.step())) {
                return e;
            }
        }
        throw new AssertionError("missing entry " + stage + "/" + stepName + " in " + t.entries());
    }
}
