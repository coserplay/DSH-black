package com.dshblack.core.sandbox;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertNotNull;
import static org.junit.Assert.assertNull;
import static org.junit.Assert.assertTrue;
import static org.junit.Assert.fail;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.Arrays;
import java.util.Collections;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

import org.junit.After;
import org.junit.Before;
import org.junit.Test;

import com.dshblack.core.TestFiles;

/** S10 acceptance A12/A13: sandbox layout, per-game isolation, zip-slip, contamination detection and purification. */
public class SandboxLayoutTest {

    private Path tmp;
    private SandboxLayout layout;

    @Before
    public void setUp() throws IOException {
        tmp = Files.createTempDirectory("dsh-sandbox-test");
        layout = SandboxLayout.create(tmp.resolve("sandbox"));
    }

    @After
    public void tearDown() {
        TestFiles.deleteRecursively(tmp);
    }

    @Test
    public void createLaysOutReadOnlyBaseAndPerGameWritableDirs() throws IOException {
        assertEquals("overlay_tainted.json", SandboxLayout.MARKER_FILE);
        assertTrue(Files.isDirectory(layout.dataDir()));
        assertTrue(Files.isDirectory(layout.baseDir()));
        assertTrue(Files.isDirectory(layout.poolDir()));
        assertTrue(Files.isDirectory(layout.overlaysDir()));
        assertTrue(Files.isDirectory(layout.quarantineDir()));
        assertTrue(Files.exists(layout.baseDir().resolve(SandboxLayout.READONLY_MARKER)));
        assertTrue(layout.listGames().isEmpty());

        SandboxLayout.GameSandbox g = layout.createGameDirs("com.example.game1");
        assertEquals("com.example.game1", g.packageName());
        assertEquals(layout.overlaysDir().resolve("com.example.game1"), g.root());
        assertTrue(Files.isDirectory(g.overlay()));
        assertTrue(Files.isDirectory(g.prefix()));
        assertTrue(Files.isDirectory(g.cache()));
        assertEquals(g.overlay(), g.layer(SandboxLayout.LayerType.OVERLAY));
        assertEquals(g.prefix(), g.layer(SandboxLayout.LayerType.PREFIX));
        assertEquals(g.cache(), g.layer(SandboxLayout.LayerType.CACHE));
        assertEquals("overlay", SandboxLayout.LayerType.OVERLAY.dirName());
        assertEquals("prefix", SandboxLayout.LayerType.PREFIX.dirName());
        assertEquals("cache", SandboxLayout.LayerType.CACHE.dirName());
        assertEquals(g.root().resolve(SandboxLayout.MARKER_FILE), g.taintMarker());
        assertFalse(g.isTainted());
        assertEquals(Collections.singletonList("com.example.game1"), layout.listGames());
    }

    @Test
    public void packageNameAndPathValidation() {
        SandboxLayout.validatePackageName("com.example.game1");
        SandboxLayout.validatePackageName("com.dshblack.app");
        SandboxLayout.validatePackageName("a.b_c.d2");
        String[] badPackages = {null, "", "game", "com..x", "1com.example", "com.1example",
                "com/x", "../com.x", "com.example/x", "com.example.game-1", "com.x y", "com.x;rm"};
        for (String pkg : badPackages) {
            try {
                SandboxLayout.validatePackageName(pkg);
                fail("expected invalid package name: " + pkg);
            } catch (IllegalArgumentException expected) {
                // ok
            }
        }
        try {
            layout.game("../evil");
            fail("game() must validate package names");
        } catch (IllegalArgumentException expected) {
            // ok
        }
        try {
            new SandboxLayout(null);
            fail("null dataDir must be rejected");
        } catch (IllegalArgumentException expected) {
            // ok
        }
    }

    @Test
    public void relativePathValidation() {
        String[] safe = {"a.txt", "dir/a/b.txt", "dir/./file", "a..b/c", "with space.txt"};
        for (String path : safe) {
            assertTrue("should be safe: " + path, SandboxLayout.isSafeRelativePath(path));
        }
        String[] unsafe = {null, "", "/abs", "../x", "a/../b", "a\\b", "C:/x", "C:\\x", "a\0b"};
        for (String path : unsafe) {
            assertFalse("should be unsafe: " + path, SandboxLayout.isSafeRelativePath(path));
        }
    }

    @Test
    public void zipSlipProtectionRejectsTraversalAbsoluteAndBackslashEntries() {
        String[] safe = {"assets/a.txt", "dir/", "./a.txt", "a/b/c.bin", "dir/file name.txt"};
        for (String entry : safe) {
            assertTrue("should accept: " + entry, SandboxLayout.isSafeZipEntry(entry));
        }
        String[] unsafe = {null, "", "   ", ".", "./", "../evil", "a/../../b", "/etc/passwd",
                "a\\..\\b", "C:/x", "C:\\x", "c:evil", "x\0.txt"};
        for (String entry : unsafe) {
            assertFalse("should reject: " + entry, SandboxLayout.isSafeZipEntry(entry));
            try {
                SandboxLayout.resolveZipTarget(tmp, entry);
                fail("resolveZipTarget must reject: " + entry);
            } catch (IllegalArgumentException expected) {
                // ok
            }
        }
        Path root = tmp.resolve("zip-root");
        assertEquals(root.resolve("b.txt"), SandboxLayout.resolveZipTarget(root, "a/../b.txt"));
        assertEquals(root.resolve("dir").resolve("a.txt"), SandboxLayout.resolveZipTarget(root, "dir/a.txt"));
        try {
            SandboxLayout.resolveZipTarget(null, "a.txt");
            fail("null root must be rejected");
        } catch (IllegalArgumentException expected) {
            // ok
        }
    }

    @Test
    public void writablePathsStayInsideTheOwnersDirsAndBaseIsNotWritable() throws IOException {
        SandboxLayout.GameSandbox g1 = layout.createGameDirs("com.example.g1");
        SandboxLayout.GameSandbox g2 = layout.createGameDirs("com.example.g2");

        assertEquals(g1.overlay().resolve("saves/slot1.dat"),
                layout.resolveWritable("com.example.g1", SandboxLayout.LayerType.OVERLAY, "saves/slot1.dat"));
        assertEquals(g1.prefix().resolve("drive_c/users/u"),
                layout.resolveWritable("com.example.g1", SandboxLayout.LayerType.PREFIX, "drive_c/users/u"));
        assertEquals(g1.cache().resolve("shaders/bin"),
                layout.resolveWritable("com.example.g1", SandboxLayout.LayerType.CACHE, "shaders/bin"));

        String[] unsafe = {null, "", "/abs", "../escape", "a/../../b", "a\\b", "C:/x"};
        for (String rel : unsafe) {
            try {
                layout.resolveWritable("com.example.g1", SandboxLayout.LayerType.OVERLAY, rel);
                fail("expected rejection of relative path: " + rel);
            } catch (IllegalArgumentException expected) {
                // ok
            }
        }

        assertEquals(layout.baseDir().resolve("base.img"), layout.resolveBase("base.img"));
        assertEquals(layout.poolDir().resolve("libs/foo.so"), layout.resolvePool("libs/foo.so"));
        try {
            layout.resolveBase("../pool/foo");
            fail("base must not escape");
        } catch (IllegalArgumentException expected) {
            // ok
        }
        try {
            layout.resolvePool("/abs/foo");
            fail("pool must reject absolute paths");
        } catch (IllegalArgumentException expected) {
            // ok
        }

        assertTrue(layout.isWritablePath(g1.overlay()));
        assertTrue(layout.isWritablePath(g1.overlay().resolve("saves/slot1.dat")));
        assertTrue(layout.isWritablePath(g1.prefix().resolve("x")));
        assertTrue(layout.isWritablePath(g1.cache().resolve("y")));
        assertFalse(layout.isWritablePath(g1.root()));
        assertFalse(layout.isWritablePath(g1.taintMarker()));
        assertFalse(layout.isWritablePath(layout.baseDir()));
        assertFalse(layout.isWritablePath(layout.baseDir().resolve("base.img")));
        assertFalse(layout.isWritablePath(layout.poolDir().resolve("libs/foo.so")));
        assertFalse(layout.isWritablePath(layout.overlaysDir()));
        assertFalse(layout.isWritablePath(layout.overlaysDir().resolve("com.example.g1")));
        assertFalse(layout.isWritablePath(layout.overlaysDir().resolve("com.example.g1/other/x")));
        assertFalse(layout.isWritablePath(tmp.resolve("outside.txt")));
        assertFalse(layout.isWritablePath(null));
        assertFalse(g1.root().equals(g2.root()));
    }

    @Test
    public void cleanOverlayProducesNoFindingsAndNoMarker() throws IOException {
        SandboxLayout.GameSandbox g = layout.createGameDirs("com.example.clean");
        Path app = g.overlay().resolve("app.so");
        Path cfg = g.overlay().resolve("cfg.json");
        TestFiles.write(app, "v1");
        TestFiles.write(cfg, "{}");
        Map<String, String> baseline = new LinkedHashMap<>();
        baseline.put("app.so", SandboxLayout.sha256(app));
        baseline.put("cfg.json", SandboxLayout.sha256(cfg));

        SandboxLayout.ContaminationReport report = layout.detectContamination("com.example.clean", baseline);

        assertFalse(report.tainted());
        assertTrue(report.findings().isEmpty());
        assertFalse(report.markerWritten());
        assertFalse(Files.exists(g.taintMarker()));
        assertFalse(g.isTainted());
        assertEquals("com.example.clean", report.packageName());

        SandboxLayout.ContaminationReport scanOnly = layout.detectContamination("com.example.clean", null);
        assertFalse(scanOnly.tainted());
        assertFalse(scanOnly.markerWritten());
        assertFalse(Files.exists(g.taintMarker()));
    }

    @Test
    public void hashMismatchWritesContaminationMarkerPersistently() throws IOException {
        SandboxLayout.GameSandbox g = layout.createGameDirs("com.example.tampered");
        Path app = g.overlay().resolve("app.so");
        TestFiles.write(app, "v1");
        Map<String, String> baseline = Collections.singletonMap("app.so", SandboxLayout.sha256(app));
        assertFalse(layout.detectContamination("com.example.tampered", baseline).tainted());

        TestFiles.write(app, "evil");
        SandboxLayout.ContaminationReport report = layout.detectContamination("com.example.tampered", baseline);

        assertTrue(report.tainted());
        assertTrue(report.markerWritten());
        List<SandboxLayout.Finding> mismatches =
                report.findingsOf(SandboxLayout.FindingType.HASH_MISMATCH);
        assertEquals(1, mismatches.size());
        assertEquals("app.so", mismatches.get(0).path());
        assertTrue(Files.isRegularFile(g.taintMarker()));
        assertTrue(g.isTainted());
        String marker = TestFiles.read(g.taintMarker());
        assertTrue(marker.contains("com.example.tampered"));
        assertTrue(marker.contains("HASH_MISMATCH"));
        assertFalse("marker tmp file must be gone", Files.exists(g.root().resolve(SandboxLayout.MARKER_FILE + ".tmp")));

        // The marker survives a clean scan-only pass and is reported as MARKER_PRESENT.
        SandboxLayout.ContaminationReport later = layout.detectContamination("com.example.tampered", null);
        assertTrue(later.tainted());
        assertEquals(1, later.findingsOf(SandboxLayout.FindingType.MARKER_PRESENT).size());
        assertTrue(later.findingsOf(SandboxLayout.FindingType.MARKER_PRESENT).get(0).path()
                .contains(SandboxLayout.MARKER_FILE));
    }

    @Test
    public void missingFilesAndOutOfBoundsBaselinePathsAreFindings() throws IOException {
        layout.createGameDirs("com.example.missing");
        Map<String, String> baseline = new LinkedHashMap<>();
        baseline.put("missing.bin", "deadbeef");
        baseline.put("../outside.dat", "deadbeef");
        baseline.put("/etc/passwd", "deadbeef");

        SandboxLayout.ContaminationReport report = layout.detectContamination("com.example.missing", baseline);

        assertTrue(report.tainted());
        assertEquals(1, report.findingsOf(SandboxLayout.FindingType.MISSING_FILE).size());
        assertEquals("missing.bin", report.findingsOf(SandboxLayout.FindingType.MISSING_FILE).get(0).path());
        assertEquals(2, report.findingsOf(SandboxLayout.FindingType.OUT_OF_BOUNDS_PATH).size());
        assertTrue(layout.game("com.example.missing").isTainted());
    }

    @Test
    public void symlinkInsideGameDirIsDetectedAsContamination() throws IOException {
        SandboxLayout.GameSandbox g = layout.createGameDirs("com.example.link");
        Path secret = tmp.resolve("secret.txt");
        TestFiles.write(secret, "secret");
        Files.createSymbolicLink(g.overlay().resolve("link.bin"), secret);

        SandboxLayout.ContaminationReport report =
                layout.detectContamination("com.example.link", Collections.<String, String>emptyMap());

        assertTrue(report.tainted());
        assertFalse(report.findingsOf(SandboxLayout.FindingType.SYMLINK).isEmpty());
        assertTrue(report.markerWritten());
        assertTrue(g.isTainted());
        assertTrue("symlink target must never be modified", Files.exists(secret));
    }

    @Test
    public void isolateMovesOnlyTheTaintedGameIntoQuarantine() throws IOException {
        SandboxLayout.GameSandbox g1 = layout.createGameDirs("com.example.g1");
        SandboxLayout.GameSandbox g2 = layout.createGameDirs("com.example.g2");
        TestFiles.write(g1.overlay().resolve("bad.bin"), "evil");
        TestFiles.write(g1.prefix().resolve("system.reg"), "reg");
        TestFiles.write(g2.overlay().resolve("good.bin"), "ok");
        layout.detectContamination("com.example.g1",
                Collections.singletonMap("bad.bin", "0000000000000000000000000000000000000000000000000000000000000000"));
        assertTrue(g1.isTainted());

        SandboxLayout.IsolationResult r1 = layout.isolateGame("com.example.g1");

        assertEquals("com.example.g1", r1.packageName());
        assertNotNull(r1.quarantinedPath());
        assertTrue(Files.isDirectory(r1.quarantinedPath()));
        assertTrue(r1.quarantinedPath().startsWith(layout.quarantineDir()));
        assertTrue(Files.exists(r1.quarantinedPath().resolve(SandboxLayout.MARKER_FILE)));
        assertEquals("evil", TestFiles.read(r1.quarantinedPath().resolve("overlay/bad.bin")));
        assertEquals("reg", TestFiles.read(r1.quarantinedPath().resolve("prefix/system.reg")));
        assertFalse(Files.exists(g1.root()));

        assertTrue(Files.isDirectory(g2.root()));
        assertEquals("ok", TestFiles.read(g2.overlay().resolve("good.bin")));
        assertFalse(g2.isTainted());
        assertEquals(Collections.singletonList("com.example.g2"), layout.listGames());

        SandboxLayout.IsolationResult r2 = layout.isolateGame("com.example.g2");
        assertNotNull(r2.quarantinedPath());
        assertTrue(Files.exists(r2.quarantinedPath().resolve(SandboxLayout.MARKER_FILE)));
        assertFalse(Files.exists(g2.root()));
        assertTrue(layout.listGames().isEmpty());

        SandboxLayout.IsolationResult absent = layout.isolateGame("com.example.absent");
        assertNull(absent.quarantinedPath());
        assertFalse(Files.exists(layout.overlaysDir().resolve("com.example.absent")));
    }

    @Test
    public void purifyRebuildsOnlyTheTargetGameAndReimportsCleanSaves() throws IOException {
        SandboxLayout.GameSandbox g1 = layout.createGameDirs("com.example.g1");
        SandboxLayout.GameSandbox g2 = layout.createGameDirs("com.example.g2");
        TestFiles.write(g1.overlay().resolve("bad.bin"), "evil");
        TestFiles.write(g1.overlay().resolve("saves/game.sav"), "tainted-save");
        TestFiles.write(g1.prefix().resolve("system.reg"), "reg");
        TestFiles.write(g1.cache().resolve("cached.bin"), "cache");
        TestFiles.write(g2.overlay().resolve("good.bin"), "ok");

        Path saves = tmp.resolve("saves-g1");
        TestFiles.write(saves.resolve("slot1.sav"), "save1");
        TestFiles.write(saves.resolve("sub/slot2.sav"), "save2");

        SandboxLayout.PurifyResult result = layout.purifyGame("com.example.g1", saves);

        assertEquals("com.example.g1", result.packageName());
        assertEquals(g1.root(), result.freshRoot());
        assertEquals(2, result.importedSaveFiles());
        assertNotNull(result.quarantinedPath());
        assertEquals("evil", TestFiles.read(result.quarantinedPath().resolve("overlay/bad.bin")));
        assertEquals("reg", TestFiles.read(result.quarantinedPath().resolve("prefix/system.reg")));

        SandboxLayout.GameSandbox fresh = layout.game("com.example.g1");
        assertFalse(fresh.isTainted());
        assertEquals("save1", TestFiles.read(fresh.overlay().resolve("saves/slot1.sav")));
        assertEquals("save2", TestFiles.read(fresh.overlay().resolve("saves/sub/slot2.sav")));
        assertFalse(Files.exists(fresh.overlay().resolve("bad.bin")));
        assertFalse(Files.exists(fresh.prefix().resolve("system.reg")));
        assertFalse(Files.exists(fresh.cache().resolve("cached.bin")));
        assertTrue(Files.isDirectory(fresh.prefix()));
        assertTrue(Files.isDirectory(fresh.cache()));
        // the old tainted overlay content was not smuggled into the fresh layer
        assertEquals("save1", TestFiles.read(fresh.overlay().resolve("saves/slot1.sav")));

        // other games are untouched
        assertEquals("ok", TestFiles.read(g2.overlay().resolve("good.bin")));
        assertFalse(g2.isTainted());
        assertEquals(Arrays.asList("com.example.g1", "com.example.g2"), layout.listGames());
    }

    @Test
    public void purifyWithoutSavesStillQuarantinesAndRebuildsFreshDirs() throws IOException {
        SandboxLayout.GameSandbox g = layout.createGameDirs("com.example.g2");
        TestFiles.write(g.overlay().resolve("old.bin"), "old");

        SandboxLayout.PurifyResult result = layout.purifyGame("com.example.g2", null);

        assertEquals(0, result.importedSaveFiles());
        assertNotNull(result.quarantinedPath());
        assertEquals("old", TestFiles.read(result.quarantinedPath().resolve("overlay/old.bin")));
        SandboxLayout.GameSandbox fresh = layout.game("com.example.g2");
        assertTrue(Files.isDirectory(fresh.overlay()));
        assertTrue(Files.isDirectory(fresh.prefix()));
        assertTrue(Files.isDirectory(fresh.cache()));
        assertFalse(Files.exists(fresh.overlay().resolve("old.bin")));
    }

    @Test
    public void purifyRejectsSavesInsideSandboxAndSymlinks() throws IOException {
        SandboxLayout.GameSandbox g = layout.createGameDirs("com.example.g1");
        TestFiles.write(g.overlay().resolve("victim.bin"), "keep-me");
        Path savesInOverlay = g.overlay().resolve("saves");
        TestFiles.write(savesInOverlay.resolve("slot1.sav"), "save");
        try {
            layout.purifyGame("com.example.g1", savesInOverlay);
            fail("saves inside the overlay sandbox must be rejected");
        } catch (IllegalArgumentException expected) {
            // ok
        }
        assertTrue("failed validation must not quarantine the game", Files.exists(g.overlay().resolve("victim.bin")));

        Path realSaves = tmp.resolve("real-saves");
        TestFiles.write(realSaves.resolve("slot1.sav"), "save");
        Path linkSaves = tmp.resolve("link-saves");
        Files.createSymbolicLink(linkSaves, realSaves);
        try {
            layout.purifyGame("com.example.g1", linkSaves);
            fail("symlinked saves dir must be rejected");
        } catch (IOException expected) {
            // ok
        }
        assertTrue(Files.exists(g.overlay().resolve("victim.bin")));

        Path savesWithLinkInside = tmp.resolve("saves-with-link");
        TestFiles.write(savesWithLinkInside.resolve("slot1.sav"), "save");
        Path outside = tmp.resolve("outside-secret.txt");
        TestFiles.write(outside, "secret");
        Files.createSymbolicLink(savesWithLinkInside.resolve("evil-link"), outside);
        try {
            layout.purifyGame("com.example.g1", savesWithLinkInside);
            fail("symlink inside saves must be rejected");
        } catch (IOException expected) {
            // ok
        }
        SandboxLayout.GameSandbox fresh = layout.game("com.example.g1");
        assertFalse(Files.exists(fresh.overlay().resolve("saves/evil-link")));
        assertTrue("symlink target must not be copied or modified", Files.exists(outside));
    }

    @Test
    public void sha256MatchesKnownVector() throws IOException {
        Path file = tmp.resolve("abc.txt");
        TestFiles.write(file, "abc");
        assertEquals("ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad",
                SandboxLayout.sha256(file));
    }
}
