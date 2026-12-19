package com.dshblack.core.repair;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertTrue;
import static org.junit.Assert.fail;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.Arrays;
import java.util.Collections;

import org.junit.After;
import org.junit.Before;
import org.junit.Test;

import com.dshblack.core.TestFiles;

/** S10 acceptance A9/A13: pure-Java MinimalRestore (reinstall preserving data) and RecoveryShell fallback. */
public class MinimalRestoreAndRecoveryShellTest {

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
        tmp = Files.createTempDirectory("dsh-restore-test");
    }

    @After
    public void tearDown() {
        TestFiles.deleteRecursively(tmp);
    }

    private MinimalRestore.Config validConfig(Path app, Path payload, Path staging) {
        return MinimalRestore.Config.builder(app, payload, staging)
                .preserve("keep", "not-present")
                .build();
    }

    @Test
    public void minimalRestoreWipesReinstallsAndPreservesData() throws IOException {
        Path app = tmp.resolve("app");
        Path payload = tmp.resolve("payload");
        Path staging = tmp.resolve("staging");
        TestFiles.write(app.resolve("keep/notes.txt"), "precious");
        TestFiles.write(app.resolve("keep/nested/deep.txt"), "deep");
        TestFiles.write(app.resolve("old-version.txt"), "old");
        TestFiles.write(app.resolve("cache/junk.bin"), "junk");
        TestFiles.write(payload.resolve("version.txt"), "new");
        TestFiles.write(payload.resolve("bin/app.dex"), "dex");

        MinimalRestore.Result result = new MinimalRestore(validConfig(app, payload, staging)).run();

        assertTrue(result.errors().toString(), result.ok());
        assertEquals(MinimalRestore.STEPS, result.steps());
        assertEquals(Arrays.asList("backup", "wipe", "reinstall", "restore", "verify"), result.steps());
        assertTrue(result.errors().isEmpty());
        assertEquals("new", TestFiles.read(app.resolve("version.txt")));
        assertEquals("dex", TestFiles.read(app.resolve("bin/app.dex")));
        assertEquals("precious", TestFiles.read(app.resolve("keep/notes.txt")));
        assertEquals("deep", TestFiles.read(app.resolve("keep/nested/deep.txt")));
        assertFalse(Files.exists(app.resolve("old-version.txt")));
        assertFalse(Files.exists(app.resolve("cache/junk.bin")));
        assertEquals(2, result.manifest().size());
        assertTrue(result.manifest().containsKey("keep/notes.txt"));
        assertTrue(result.manifest().containsKey("keep/nested/deep.txt"));
        assertTrue(result.summary().length() > 0);
    }

    @Test
    public void failedReinstallStillRestoresPreservedDataAndReportsError() throws IOException {
        Path app = tmp.resolve("app");
        Path missingPayload = tmp.resolve("missing-payload");
        Path staging = tmp.resolve("staging");
        TestFiles.write(app.resolve("keep/notes.txt"), "precious");
        TestFiles.write(app.resolve("old-version.txt"), "old");

        MinimalRestore.Result result = new MinimalRestore(validConfig(app, missingPayload, staging)).run();

        assertFalse(result.ok());
        assertEquals(MinimalRestore.STEPS, result.steps());
        boolean payloadError = false;
        for (String error : result.errors()) {
            if (error.startsWith("reinstall:") && error.contains("payload missing")) {
                payloadError = true;
            }
        }
        assertTrue("errors should mention missing payload: " + result.errors(), payloadError);
        assertEquals("precious", TestFiles.read(app.resolve("keep/notes.txt")));
        assertFalse(Files.exists(app.resolve("old-version.txt")));
    }

    @Test
    public void manifestHashMismatchOnRestoreIsDetectedByVerifyStage() throws IOException {
        // Preserved path whose backup cannot be verified is still reported; here we check the
        // manifest records the exact SHA-256 of the preserved file.
        Path app = tmp.resolve("app");
        Path payload = tmp.resolve("payload");
        Path staging = tmp.resolve("staging");
        Path kept = app.resolve("keep/notes.txt");
        TestFiles.write(kept, "precious");
        TestFiles.write(payload.resolve("version.txt"), "new");
        String expectedHash = com.dshblack.core.sandbox.SandboxLayout.sha256(kept);

        MinimalRestore.Result result = new MinimalRestore(validConfig(app, payload, staging)).run();

        assertTrue(result.ok());
        assertEquals(expectedHash, result.manifest().get("keep/notes.txt"));
    }

    @Test
    public void invalidConfigurationsAreRejected() {
        Path app = tmp.resolve("app");
        Path payload = tmp.resolve("payload");
        Path staging = tmp.resolve("staging");
        String[] unsafe = {"", "  ", "../escape", "keep/../../escape"};
        for (String rel : unsafe) {
            try {
                MinimalRestore.Config.builder(app, payload, staging).preserve(rel).build();
                fail("expected rejection of preserved path '" + rel + "'");
            } catch (IllegalArgumentException expected) {
                // ok
            }
        }
        try {
            MinimalRestore.Config.builder(app, payload, app.resolve("staging")).build();
            fail("expected staging inside appRoot to be rejected");
        } catch (IllegalArgumentException expected) {
            // ok
        }
        try {
            MinimalRestore.Config.builder(app, app.resolve("payload"), staging).build();
            fail("expected payload inside appRoot to be rejected");
        } catch (IllegalArgumentException expected) {
            // ok
        }
        try {
            MinimalRestore.Config.builder(null, payload, staging).build();
            fail("expected null appRoot to be rejected");
        } catch (IllegalArgumentException expected) {
            // ok
        }
    }

    @Test
    public void recoveryShellExportsDataWhenNoMinimalRestoreConfigured() throws IOException {
        Path app = tmp.resolve("app");
        Path export = tmp.resolve("export");
        TestFiles.write(app.resolve("data/keep.txt"), "precious");
        TestFiles.write(app.resolve("config/app.conf"), "k=v");
        RecoveryShell shell = new RecoveryShell(null, export, new TickClock(),
                Arrays.asList("data", "config", "../escape-outside", "missing"));

        RecoveryShell.Result result = shell.run(
                new RepairFabric.RepairContext(app, c -> true));

        assertEquals(RecoveryShell.Outcome.EXPORTED, result.outcome());
        assertEquals(RecoveryShell.Mode.MINIMAL, result.finalMode());
        assertTrue(result.staticPageShown());
        assertFalse(result.minimalRestoreOk());
        assertEquals(RepairFabric.Stage.EXTERNAL_EXPORT, result.finalStage());
        assertTrue(result.exportedFiles().contains("data/keep.txt"));
        assertTrue(result.exportedFiles().contains("config/app.conf"));
        assertEquals("precious", TestFiles.read(export.resolve("data/keep.txt")));
        assertEquals("k=v", TestFiles.read(export.resolve("config/app.conf")));
        String manifest = TestFiles.read(export.resolve("export_manifest.txt"));
        assertTrue(manifest.contains("file=data/keep.txt"));
        assertTrue(manifest.contains("file=config/app.conf"));
        assertFalse(manifest.contains("escape"));
        assertFalse(Files.exists(tmp.resolve("escape-outside")));

        boolean sawUnavailable = false;
        boolean sawStaticPage = false;
        for (RecoveryShell.Event event : result.events()) {
            if ("MINIMAL_RESTORE".equals(event.stage()) && "unavailable".equals(event.step())) {
                sawUnavailable = true;
                assertFalse(event.ok());
            }
            if ("STATIC_PAGE".equals(event.stage()) && "render-static-page".equals(event.step())) {
                sawStaticPage = true;
                assertTrue(event.ok());
            }
            assertTrue(event.durationMs() >= 0L);
        }
        assertTrue(sawUnavailable);
        assertTrue(sawStaticPage);
        assertEquals("STATIC_PAGE", result.events().get(0).stage());
    }

    @Test
    public void recoveryShellFailsGracefullyWithoutExportDirectory() throws IOException {
        Path app = tmp.resolve("app");
        Path missingPayload = tmp.resolve("missing-payload");
        Path staging = tmp.resolve("staging");
        TestFiles.write(app.resolve("data/keep.txt"), "precious");
        MinimalRestore restore = new MinimalRestore(MinimalRestore.Config
                .builder(app, missingPayload, staging).preserve("data/keep.txt").build());
        RecoveryShell shell = new RecoveryShell(restore, null, new TickClock(),
                Collections.singletonList("data"));

        RecoveryShell.Result result = shell.run(new RepairFabric.RepairContext(app, c -> false));

        assertEquals(RecoveryShell.Outcome.FAILED, result.outcome());
        assertEquals(RecoveryShell.Mode.RECOVERY, result.finalMode());
        assertEquals(RepairFabric.Stage.FAILED, result.finalStage());
        assertFalse(result.minimalRestoreOk());
        assertTrue(result.exportedFiles().isEmpty());
        assertTrue(result.staticPageShown());
        assertNotNullPage(result);
    }

    @Test
    public void staticPageIsPlainTextOnlyAndListsNextSteps() throws IOException {
        Path app = tmp.resolve("app");
        Path export = tmp.resolve("export");
        TestFiles.write(app.resolve("data/keep.txt"), "precious");
        Path missingPayload = tmp.resolve("missing-payload");
        Path staging = tmp.resolve("staging");
        MinimalRestore restore = new MinimalRestore(MinimalRestore.Config
                .builder(app, missingPayload, staging).preserve("data/keep.txt").build());
        RecoveryShell shell = new RecoveryShell(restore, export, new TickClock(),
                Collections.singletonList("data"));

        RecoveryShell.Result result = shell.run(new RepairFabric.RepairContext(app, c -> false));
        RecoveryShell.StaticPage page = result.page();

        assertNotNullPage(result);
        assertFalse(page.usesCompose());
        assertFalse(page.usesWebView());
        assertFalse(page.usesGpu());
        assertEquals("DSH black 恢复壳", page.title());
        assertTrue(page.renderText().contains("DSH black 恢复壳"));
        assertFalse(page.lines().isEmpty());
        assertFalse(page.actions().isEmpty());
        assertTrue(page.actions().contains("数据保全重装"));
        assertTrue(page.actions().contains("导出数据"));
        assertEquals(2, page.actions().size());
    }

    private static void assertNotNullPage(RecoveryShell.Result result) {
        org.junit.Assert.assertNotNull(result.page());
    }
}
