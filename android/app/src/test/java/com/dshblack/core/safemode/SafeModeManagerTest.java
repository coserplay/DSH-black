package com.dshblack.core.safemode;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertTrue;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.List;

import org.junit.After;
import org.junit.Before;
import org.junit.Test;

import com.dshblack.core.TestFiles;

/** S10 acceptance A8/A12: crash-safe safe-mode state, threshold, entry/exit, watchdog. */
public class SafeModeManagerTest {

    private Path dir;

    @Before
    public void setUp() throws IOException {
        dir = Files.createTempDirectory("dsh-safemode-test");
    }

    @After
    public void tearDown() {
        TestFiles.deleteRecursively(dir);
    }

    private Path stateFile() {
        return dir.resolve("state").resolve("safe_mode.state");
    }

    @Test
    public void freshStateStartsNormalAndHealthyBootResetsCounter() {
        SafeModeManager manager = new SafeModeManager(stateFile());
        SafeModeManager.StartupDecision first = manager.onProcessStart();

        assertFalse(first.enterSafeMode());
        assertFalse(first.recoveryShell());
        assertFalse(first.previousBootCrashed());
        assertEquals(0, first.crashCount());
        assertEquals("normal", first.reason());
        assertTrue(manager.readState().isInBoot());
        assertEquals(0, manager.readState().crashCount());

        manager.markHealthy();
        SafeModeManager.State healthy = manager.readState();
        assertFalse(healthy.isInBoot());
        assertEquals(0, healthy.crashCount());
        assertEquals("healthy", healthy.lastReason());
        assertFalse(healthy.isSafeMode());

        SafeModeManager.StartupDecision second = new SafeModeManager(stateFile()).onProcessStart();
        assertFalse(second.enterSafeMode());
        assertEquals(0, second.crashCount());
        assertFalse(second.previousBootCrashed());
        assertEquals("normal", second.reason());
    }

    @Test
    public void consecutiveBootCrashesReachSafeModeThreshold() {
        SafeModeManager first = new SafeModeManager(stateFile());
        assertFalse(first.onProcessStart().enterSafeMode());
        // crash #1: process dies before markHealthy
        SafeModeManager second = new SafeModeManager(stateFile());
        SafeModeManager.StartupDecision d2 = second.onProcessStart();
        assertTrue(d2.previousBootCrashed());
        assertEquals(1, d2.crashCount());
        assertFalse(d2.enterSafeMode());
        assertEquals("previous-boot-crashed", d2.reason());
        // crash #2: still no markHealthy → threshold (2) reached
        SafeModeManager third = new SafeModeManager(stateFile());
        SafeModeManager.StartupDecision d3 = third.onProcessStart();
        assertTrue(d3.previousBootCrashed());
        assertEquals(2, d3.crashCount());
        assertTrue(d3.enterSafeMode());
        assertFalse(d3.recoveryShell());
        assertEquals("consecutive-crash", d3.reason());
        assertTrue(third.isInSafeMode());
        assertEquals("consecutive-crash", third.readState().lastReason());
    }

    @Test
    public void healthyBootAfterSingleCrashResetsConsecutiveCount() {
        new SafeModeManager(stateFile()).onProcessStart(); // crash #1
        SafeModeManager second = new SafeModeManager(stateFile());
        SafeModeManager.StartupDecision d2 = second.onProcessStart();
        assertEquals(1, d2.crashCount());
        assertFalse(d2.enterSafeMode());
        second.markHealthy();
        assertEquals(0, second.readState().crashCount());

        SafeModeManager.StartupDecision d3 = new SafeModeManager(stateFile()).onProcessStart();
        assertEquals(0, d3.crashCount());
        assertFalse(d3.enterSafeMode());
        assertFalse(d3.previousBootCrashed());
    }

    @Test
    public void customThresholdIsRespected() {
        SafeModeManager m = new SafeModeManager(stateFile(), 3, 500L);
        assertEquals(3, m.crashThreshold());
        assertEquals(500L, m.watchdogTimeoutMs());
        assertFalse(new SafeModeManager(stateFile(), 3, 500L).onProcessStart().enterSafeMode()); // boot 1, no crash seen yet
        SafeModeManager.StartupDecision d2 = new SafeModeManager(stateFile(), 3, 500L).onProcessStart(); // crash #1
        assertEquals(1, d2.crashCount());
        assertFalse(d2.enterSafeMode());
        SafeModeManager.StartupDecision d3 = new SafeModeManager(stateFile(), 3, 500L).onProcessStart(); // crash #2
        assertEquals(2, d3.crashCount());
        assertFalse(d3.enterSafeMode());
        SafeModeManager.StartupDecision d4 = new SafeModeManager(stateFile(), 3, 500L).onProcessStart(); // crash #3
        assertEquals(3, d4.crashCount());
        assertTrue(d4.enterSafeMode());
    }

    @Test
    public void safeModePersistsAcrossBootsUntilExplicitExit() {
        new SafeModeManager(stateFile()).onProcessStart();
        new SafeModeManager(stateFile()).onProcessStart();
        SafeModeManager safe = new SafeModeManager(stateFile());
        assertTrue(safe.onProcessStart().enterSafeMode());
        safe.markHealthy();
        // active-safe-mode boot without crash must still start in safe mode
        SafeModeManager next = new SafeModeManager(stateFile());
        SafeModeManager.StartupDecision d = next.onProcessStart();
        assertTrue(d.enterSafeMode());
        assertFalse(d.recoveryShell());
        assertFalse(d.previousBootCrashed());
        assertEquals("safe-mode-running", d.reason());
        next.markHealthy();
        assertTrue(next.readState().isSafeMode());
        assertEquals("safe-mode-running", next.readState().lastReason());
        assertTrue(safe.isInSafeMode());

        assertTrue(next.exitSafeMode());
        SafeModeManager.State exited = next.readState();
        assertFalse(exited.isSafeMode());
        assertEquals(0, exited.crashCount());
        assertFalse(exited.isInBoot());
        assertEquals("exited-safe-mode", exited.lastReason());

        SafeModeManager.StartupDecision after = new SafeModeManager(stateFile()).onProcessStart();
        assertFalse(after.enterSafeMode());
        assertEquals("normal", after.reason());
    }

    @Test
    public void crashWhileAlreadyInSafeModeRequestsRecoveryShell() {
        SafeModeManager manager = new SafeModeManager(stateFile());
        manager.onProcessStart();
        manager.markHealthy();
        manager.enterSafeMode("manual-test");
        SafeModeManager crash = new SafeModeManager(stateFile());
        crash.onProcessStart(); // inBoot = true, dies without markHealthy
        SafeModeManager.StartupDecision d = new SafeModeManager(stateFile()).onProcessStart();
        assertTrue(d.previousBootCrashed());
        assertTrue(d.enterSafeMode());
        assertTrue(d.recoveryShell());
        assertEquals("safe-mode-crash", d.reason());
        assertEquals(1, d.crashCount());
    }

    @Test
    public void corruptStateFileIsQuarantinedAndReset() throws IOException {
        Files.createDirectories(stateFile().getParent());
        TestFiles.write(stateFile(), "this is not a valid state file\n");
        SafeModeManager manager = new SafeModeManager(stateFile());
        SafeModeManager.StartupDecision d = manager.onProcessStart();

        assertTrue(d.stateCorrupt());
        assertFalse(d.enterSafeMode());
        assertEquals(0, d.crashCount());
        assertEquals("normal", d.reason());
        assertTrue(Files.exists(stateFile().resolveSibling("safe_mode.state.corrupt")));
        assertEquals("this is not a valid state file\n",
                TestFiles.read(stateFile().resolveSibling("safe_mode.state.corrupt")));
        // state file was rewritten with a valid, checksummed record
        String rewritten = TestFiles.read(stateFile());
        assertTrue(rewritten.contains("crc="));
        assertTrue(rewritten.contains("inBoot=true"));
        assertFalse(manager.isInSafeMode());
    }

    @Test
    public void tamperedChecksumIsTreatedAsCorrupt() throws IOException {
        SafeModeManager manager = new SafeModeManager(stateFile());
        manager.onProcessStart();
        manager.markHealthy();
        manager.enterSafeMode("manual");
        String content = TestFiles.read(stateFile());
        String tampered = content.replace("safeMode=true", "safeMode=false");
        TestFiles.write(stateFile(), tampered);

        SafeModeManager.StartupDecision d = new SafeModeManager(stateFile()).onProcessStart();
        assertTrue(d.stateCorrupt());
        assertFalse(d.enterSafeMode());
    }

    @Test
    public void writesAreAtomicAndLeaveNoTempFile() throws IOException {
        SafeModeManager manager = new SafeModeManager(stateFile());
        manager.onProcessStart();
        manager.markHealthy();
        manager.enterSafeMode("manual");
        manager.exitSafeMode();

        List<Path> files = new ArrayList<>();
        try (java.util.stream.Stream<Path> list = Files.list(stateFile().getParent())) {
            list.forEach(files::add);
        }
        assertEquals("only the state file should remain: " + files, 1, files.size());
        assertEquals(stateFile().getFileName(), files.get(0).getFileName());
        String content = TestFiles.read(stateFile());
        assertTrue(content.startsWith("version="));
        assertTrue(content.trim().endsWith("crc=" + content.trim().substring(
                content.trim().lastIndexOf("crc=") + 4)));
    }

    @Test
    public void watchdogForcesSafeModeWhenHealthPingGoesSilent() {
        SafeModeManager manager = new SafeModeManager(stateFile());
        manager.onProcessStart();
        manager.markHealthy();
        manager.recordHealthPing(1_000L);

        SafeModeManager.WatchdogVerdict ok = manager.watchdogTick(5_000L);
        assertFalse(ok.forcedNow());
        assertFalse(ok.safeModeActive());
        assertEquals(4_000L, ok.silentMs());

        // exactly at the timeout boundary: not yet timed out (strictly greater required)
        SafeModeManager.WatchdogVerdict atBoundary = manager.watchdogTick(11_000L);
        assertFalse(atBoundary.forcedNow());
        assertFalse(atBoundary.safeModeActive());

        SafeModeManager.WatchdogVerdict forced = manager.watchdogTick(11_001L);
        assertTrue(forced.forcedNow());
        assertTrue(forced.safeModeActive());
        assertEquals("watchdog-timeout", forced.reason());
        assertTrue(manager.isInSafeMode());
        assertEquals("watchdog-timeout", manager.readState().lastReason());

        // repeated ticks never exit safe mode on their own
        SafeModeManager.WatchdogVerdict again = manager.watchdogTick(12_000L);
        assertFalse(again.forcedNow());
        assertTrue(again.safeModeActive());
        assertEquals("watchdog-timeout-already-safe", again.reason());
        assertTrue(manager.isInSafeMode());

        // persisted for the next process start
        SafeModeManager.StartupDecision next = new SafeModeManager(stateFile()).onProcessStart();
        assertTrue(next.enterSafeMode());
        assertEquals("watchdog-timeout", next.reason());
    }

    @Test
    public void watchdogIgnoresMissingPingAndRespectsFreshPing() {
        SafeModeManager manager = new SafeModeManager(stateFile(), 2, 500L);
        manager.onProcessStart();
        manager.markHealthy();
        // no ping yet → silentMs is 0, never forces
        SafeModeManager.WatchdogVerdict beforeAnyPing = manager.watchdogTick(100_000L);
        assertFalse(beforeAnyPing.forcedNow());
        assertFalse(beforeAnyPing.safeModeActive());

        manager.recordHealthPing(10_000L);
        assertFalse(manager.watchdogTick(10_400L).forcedNow());
        assertTrue(manager.watchdogTick(10_501L).forcedNow());
    }

    @Test
    public void startupTimeoutAndAbnormalStartReachThreshold() {
        SafeModeManager manager = new SafeModeManager(stateFile());
        manager.onProcessStart();
        assertFalse(manager.recordStartupTimeout());
        assertEquals(1, manager.readState().crashCount());
        assertEquals("startup-timeout", manager.readState().lastReason());
        assertTrue(manager.recordAbnormalStart("render-frozen"));
        assertTrue(manager.isInSafeMode());
        assertEquals(2, manager.readState().crashCount());
        assertEquals("render-frozen", manager.readState().lastReason());
        assertFalse(manager.readState().isInBoot());
    }
}
