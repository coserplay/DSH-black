package com.dshblack.core.repair;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.List;
import java.util.stream.Stream;

/**
 * {@code RecoveryShell} — the {@code :recovery} / {@code :minimal} fallback chain (S10 / A9).
 *
 * <p>Pure Java (no android.* imports). It is entered when the repair tool itself crashes and
 * executes, in order:</p>
 * <ol>
 *   <li>show a minimal static page — plain text only, explicitly no Compose, no WebView, no GPU
 *       ({@link StaticPage#usesCompose()}, {@link StaticPage#usesWebView()},
 *       {@link StaticPage#usesGpu()} are always {@code false});</li>
 *   <li>{@link MinimalRestore} ({@code :minimal} process): data-preserving overwrite reinstall;</li>
 *   <li>if the restore fails or the system is still unhealthy: export the preserved data to an
 *       external directory and offer guided reinstall.</li>
 * </ol>
 *
 * <p>Android wiring: {@code SafeModeActivity} is the plain-framework screen that can host this
 * flow; the actual services / processes arrive in later slices.</p>
 */
public final class RecoveryShell {

    /** Process mode of the shell. */
    public enum Mode {
        /** {@code :recovery} — the repair tool crashed, shell is in control. */
        RECOVERY,
        /** {@code :minimal} — data-preserving overwrite reinstall / export phase. */
        MINIMAL
    }

    /** Final outcome of a recovery-shell run. */
    public enum Outcome {
        /** MinimalRestore succeeded and the system is healthy again. */
        RESTORED,
        /** Preserved data was exported to an external directory; guided reinstall offered. */
        EXPORTED,
        /** Neither restore nor export worked. */
        FAILED
    }

    /** Paths exported by default when the user data must leave the app. */
    public static final List<String> DEFAULT_EXPORT_PATHS = Collections.unmodifiableList(
            Arrays.asList("data", "credentials", "memory"));

    /** Minimal static page model; never pulls in Compose, WebView or GPU rendering. */
    public static final class StaticPage {
        private final String title;
        private final List<String> lines;
        private final List<String> actions;

        public StaticPage(String title, List<String> lines, List<String> actions) {
            this.title = title == null ? "" : title;
            this.lines = Collections.unmodifiableList(new ArrayList<>(lines == null ? Collections.<String>emptyList() : lines));
            this.actions = Collections.unmodifiableList(new ArrayList<>(actions == null ? Collections.<String>emptyList() : actions));
        }

        public String title() {
            return title;
        }

        public List<String> lines() {
            return lines;
        }

        public List<String> actions() {
            return actions;
        }

        public boolean usesCompose() {
            return false;
        }

        public boolean usesWebView() {
            return false;
        }

        public boolean usesGpu() {
            return false;
        }

        /** Plain-text rendering of the page (what the static screen shows). */
        public String renderText() {
            StringBuilder sb = new StringBuilder();
            sb.append(title).append('\n');
            for (String line : lines) {
                sb.append(line).append('\n');
            }
            if (!actions.isEmpty()) {
                sb.append("操作: ").append(actions).append('\n');
            }
            return sb.toString();
        }

        @Override
        public String toString() {
            return "StaticPage{" + title + ", lines=" + lines.size() + ", actions=" + actions.size() + "}";
        }
    }

    /** One event in the shell transcript. */
    public static final class Event {
        private final String stage;
        private final String step;
        private final boolean ok;
        private final long durationMs;
        private final String detail;

        public Event(String stage, String step, boolean ok, long durationMs, String detail) {
            this.stage = stage;
            this.step = step;
            this.ok = ok;
            this.durationMs = durationMs;
            this.detail = detail == null ? "" : detail;
        }

        public String stage() {
            return stage;
        }

        public String step() {
            return step;
        }

        public boolean ok() {
            return ok;
        }

        public long durationMs() {
            return durationMs;
        }

        public String detail() {
            return detail;
        }

        @Override
        public String toString() {
            return stage + "/" + step + "=" + (ok ? "SUCCESS" : "FAILED")
                    + (detail.isEmpty() ? "" : " (" + detail + ")");
        }
    }

    /** Result of {@link #run(RepairFabric.RepairContext)}. */
    public static final class Result {
        private final Mode finalMode;
        private final Outcome outcome;
        private final List<Event> events;
        private final StaticPage page;
        private final boolean staticPageShown;
        private final boolean minimalRestoreOk;
        private final List<String> exportedFiles;
        private final RepairFabric.Stage finalStage;

        Result(Mode finalMode, Outcome outcome, List<Event> events, StaticPage page,
               boolean staticPageShown, boolean minimalRestoreOk, List<String> exportedFiles,
               RepairFabric.Stage finalStage) {
            this.finalMode = finalMode;
            this.outcome = outcome;
            this.events = Collections.unmodifiableList(new ArrayList<>(events));
            this.page = page;
            this.staticPageShown = staticPageShown;
            this.minimalRestoreOk = minimalRestoreOk;
            this.exportedFiles = Collections.unmodifiableList(new ArrayList<>(exportedFiles));
            this.finalStage = finalStage;
        }

        public Mode finalMode() {
            return finalMode;
        }

        public Outcome outcome() {
            return outcome;
        }

        public List<Event> events() {
            return events;
        }

        public StaticPage page() {
            return page;
        }

        public boolean staticPageShown() {
            return staticPageShown;
        }

        /** True only when MinimalRestore itself reported success. */
        public boolean minimalRestoreOk() {
            return minimalRestoreOk;
        }

        /** Paths (relative to the export directory) that were exported. */
        public List<String> exportedFiles() {
            return exportedFiles;
        }

        public RepairFabric.Stage finalStage() {
            return finalStage;
        }

        @Override
        public String toString() {
            return "RecoveryShell.Result{finalMode=" + finalMode + ", outcome=" + outcome
                    + ", exportedFiles=" + exportedFiles + ", events=" + events + "}";
        }
    }

    private final MinimalRestore minimalRestore;
    private final Path exportDir;
    private final RepairFabric.Clock clock;
    private final List<String> exportRelativePaths;

    public RecoveryShell(MinimalRestore minimalRestore, Path exportDir) {
        this(minimalRestore, exportDir, new RepairFabric.SystemClock(), DEFAULT_EXPORT_PATHS);
    }

    public RecoveryShell(MinimalRestore minimalRestore, Path exportDir, RepairFabric.Clock clock,
                         List<String> exportRelativePaths) {
        if (clock == null) {
            throw new IllegalArgumentException("clock must not be null");
        }
        this.minimalRestore = minimalRestore;
        this.exportDir = exportDir;
        this.clock = clock;
        this.exportRelativePaths = exportRelativePaths == null
                ? DEFAULT_EXPORT_PATHS : Collections.unmodifiableList(new ArrayList<>(exportRelativePaths));
    }

    /** Runs the whole fallback chain; never throws for restore/export failures. */
    public Result run(RepairFabric.RepairContext ctx) {
        if (ctx == null) {
            throw new IllegalArgumentException("ctx must not be null");
        }
        List<Event> events = new ArrayList<>();

        // 1. Minimal static page (no Compose / WebView / GPU).
        long t0 = clock.nowMs();
        StaticPage page = buildStaticPage();
        events.add(new Event("STATIC_PAGE", "render-static-page", true,
                Math.max(0L, clock.nowMs() - t0), page.title()));

        // 2. MinimalRestore (:minimal process): data-preserving overwrite reinstall.
        boolean minimalRestoreOk = false;
        boolean restored = false;
        if (minimalRestore != null) {
            long t1 = clock.nowMs();
            MinimalRestore.Result mr = minimalRestore.run();
            minimalRestoreOk = mr.ok();
            events.add(new Event("MINIMAL_RESTORE", "overwrite-reinstall-preserve-data", mr.ok(),
                    Math.max(0L, clock.nowMs() - t1), mr.summary()));
            if (mr.ok()) {
                long t2 = clock.nowMs();
                boolean healthy = ctx.healthy();
                events.add(new Event("MINIMAL_RESTORE", "health-probe", healthy,
                        Math.max(0L, clock.nowMs() - t2), healthy ? "healthy" : "still unhealthy"));
                restored = healthy;
            }
        } else {
            events.add(new Event("MINIMAL_RESTORE", "unavailable", false, 0L,
                    "no MinimalRestore configured"));
        }
        if (restored) {
            return new Result(Mode.MINIMAL, Outcome.RESTORED, events, page, true, minimalRestoreOk,
                    Collections.<String>emptyList(), RepairFabric.Stage.MINIMAL_RESTORE);
        }

        // 3. External export + guided reinstall.
        long t3 = clock.nowMs();
        ExportOutcome export = exportPreservedData(ctx);
        events.add(new Event("EXTERNAL_EXPORT", "export-preserved-data", export.ok,
                Math.max(0L, clock.nowMs() - t3),
                export.ok ? ("exported " + export.files.size() + " file(s) to " + exportDir) : export.error));
        if (export.ok) {
            return new Result(Mode.MINIMAL, Outcome.EXPORTED, events, page, true, minimalRestoreOk,
                    export.files, RepairFabric.Stage.EXTERNAL_EXPORT);
        }
        return new Result(Mode.RECOVERY, Outcome.FAILED, events, page, true, minimalRestoreOk,
                Collections.<String>emptyList(), RepairFabric.Stage.FAILED);
    }

    private StaticPage buildStaticPage() {
        List<String> lines = new ArrayList<>();
        lines.add("修复工具发生异常，已切换到恢复壳（RecoveryShell）。");
        lines.add("当前为极简静态页：不依赖 Compose / WebView / GPU。");
        List<String> preserved = minimalRestore != null
                ? minimalRestore.config().preservedPaths()
                : Collections.<String>singletonList("用户数据");
        lines.add("下一步：数据保全覆盖重装（保留 " + preserved + "）。");
        lines.add("若重装仍失败：将数据导出到外部目录并引导重装。");
        List<String> actions = new ArrayList<>();
        actions.add("数据保全重装");
        actions.add("导出数据");
        return new StaticPage("DSH black 恢复壳", lines, actions);
    }

    private ExportOutcome exportPreservedData(RepairFabric.RepairContext ctx) {
        if (exportDir == null) {
            return ExportOutcome.fail("no export directory configured");
        }
        try {
            Path out = exportDir.toAbsolutePath().normalize();
            Files.createDirectories(out);
            List<String> exported = new ArrayList<>();
            Path root = ctx.root();
            if (root != null) {
                Path absRoot = root.toAbsolutePath().normalize();
                for (String rel : exportRelativePaths) {
                    Path src = absRoot.resolve(rel.replace('\\', '/')).normalize();
                    if (src.equals(absRoot) || !src.startsWith(absRoot)) {
                        continue;
                    }
                    if (!Files.exists(src)) {
                        continue;
                    }
                    Path dst = out.resolve(rel.replace('\\', '/')).normalize();
                    if (!dst.startsWith(out)) {
                        continue;
                    }
                    MinimalRestore.copyTreeRaw(src, dst);
                    collectFiles(src, rel.replace('\\', '/'), exported);
                }
            }
            Collections.sort(exported);
            StringBuilder manifest = new StringBuilder();
            for (String f : exported) {
                manifest.append("file=").append(f).append('\n');
            }
            Files.write(out.resolve("export_manifest.txt"), manifest.toString().getBytes(StandardCharsets.UTF_8));
            return ExportOutcome.ok(exported);
        } catch (IOException | RuntimeException e) {
            return ExportOutcome.fail(describe(e));
        }
    }

    private static void collectFiles(Path src, String prefix, List<String> out) throws IOException {
        if (Files.isRegularFile(src)) {
            out.add(prefix);
            return;
        }
        if (!Files.isDirectory(src)) {
            return;
        }
        try (Stream<Path> walk = Files.walk(src)) {
            walk.filter(Files::isRegularFile).forEach(p -> {
                String rel = src.relativize(p).toString().replace('\\', '/');
                out.add(prefix + "/" + rel);
            });
        }
    }

    private static String describe(Throwable t) {
        String name = t.getClass().getSimpleName();
        String msg = t.getMessage();
        return (msg == null || msg.isEmpty()) ? name : name + ": " + msg;
    }

    private static final class ExportOutcome {
        final boolean ok;
        final List<String> files;
        final String error;

        private ExportOutcome(boolean ok, List<String> files, String error) {
            this.ok = ok;
            this.files = files;
            this.error = error;
        }

        static ExportOutcome ok(List<String> files) {
            return new ExportOutcome(true, files, "");
        }

        static ExportOutcome fail(String error) {
            return new ExportOutcome(false, Collections.<String>emptyList(), error);
        }
    }
}
