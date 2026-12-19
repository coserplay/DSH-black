package com.dshblack.core.sandbox;

import java.io.IOException;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.nio.file.AtomicMoveNotSupportedException;
import java.nio.file.Files;
import java.nio.file.LinkOption;
import java.nio.file.Path;
import java.nio.file.StandardCopyOption;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.ArrayList;
import java.util.Collections;
import java.util.Comparator;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.regex.Pattern;
import java.util.stream.Stream;

/**
 * Sandbox layout for the game area (S10 / A13).
 *
 * <p>Pure Java (no android.* imports). Directory layout under {@code dataDir}:</p>
 * <pre>
 *   &lt;dataDir&gt;/base/                         read-only base layer ("ro image")
 *   &lt;dataDir&gt;/base/.readonly                 marker: base layer is read-only
 *   &lt;dataDir&gt;/pool/                         shared read-only pool
 *   &lt;dataDir&gt;/overlays/&lt;pkg&gt;/overlay/       per-game independent writable layer
 *   &lt;dataDir&gt;/overlays/&lt;pkg&gt;/prefix/        per-game independent prefix
 *   &lt;dataDir&gt;/overlays/&lt;pkg&gt;/cache/         per-game independent cache
 *   &lt;dataDir&gt;/overlays/&lt;pkg&gt;/overlay_tainted.json   contamination marker
 *   &lt;dataDir&gt;/quarantine/&lt;pkg&gt;-&lt;ts&gt;/       isolated (quarantined) tainted layer
 * </pre>
 *
 * <p>Properties:</p>
 * <ul>
 *   <li>Base layer and shared pool are read-only: {@link #resolveBase(String)} and
 *       {@link #resolvePool(String)} only hand out paths after traversal validation, and
 *       {@link #isWritablePath(Path)} returns {@code false} for them.</li>
 *   <li>Every game gets its own writable layer, prefix and cache; removing one game's
 *       directories never touches another game.</li>
 *   <li>Zip-slip protection: {@link #isSafeZipEntry(String)} rejects {@code ..} segments,
 *       absolute paths, drive letters, backslashes, NUL bytes and symlink-style entries.</li>
 *   <li>Contamination detection: hash reconciliation of the writable layer against a baseline
 *       manifest plus out-of-bounds path / symlink inspection; a tainted layer gets an
 *       {@code overlay_tainted.json} marker.</li>
 *   <li>Isolation moves only the tainted game's layer to quarantine; purification rebuilds
 *       fresh writable directories and re-imports saves from a location stored elsewhere
 *       (never from inside the tainted layer).</li>
 * </ul>
 */
public final class SandboxLayout {

    /** Marker file written into a game's overlay directory when contamination is detected. */
    public static final String MARKER_FILE = "overlay_tainted.json";
    /** Marker file in the base layer declaring it read-only. */
    public static final String READONLY_MARKER = ".readonly";

    private static final Pattern PACKAGE_NAME = Pattern.compile("^[a-zA-Z][a-zA-Z0-9_]*(\\.[a-zA-Z][a-zA-Z0-9_]*)+$");
    private static final Pattern DRIVE_PREFIX = Pattern.compile("^[a-zA-Z]:");
    private static final char[] HEX = "0123456789abcdef".toCharArray();

    /** Per-game writable directory kinds. */
    public enum LayerType {
        /** Independent writable layer (overlay/upper). */
        OVERLAY("overlay"),
        /** Independent prefix (e.g. wine prefix). */
        PREFIX("prefix"),
        /** Independent cache. */
        CACHE("cache");

        private final String dirName;

        LayerType(String dirName) {
            this.dirName = dirName;
        }

        public String dirName() {
            return dirName;
        }
    }

    /** Kind of contamination finding. */
    public enum FindingType {
        MARKER_PRESENT,
        HASH_MISMATCH,
        MISSING_FILE,
        OUT_OF_BOUNDS_PATH,
        SYMLINK,
        UNSAFE_PATH
    }

    public static final class Finding {
        private final FindingType type;
        private final String path;
        private final String detail;

        public Finding(FindingType type, String path, String detail) {
            this.type = type;
            this.path = path;
            this.detail = detail == null ? "" : detail;
        }

        public FindingType type() {
            return type;
        }

        public String path() {
            return path;
        }

        public String detail() {
            return detail;
        }

        @Override
        public String toString() {
            return type + "(" + path + (detail.isEmpty() ? "" : ": " + detail) + ")";
        }
    }

    /** Result of contamination detection for one game. */
    public static final class ContaminationReport {
        private final String packageName;
        private final List<Finding> findings;
        private final boolean markerWritten;

        ContaminationReport(String packageName, List<Finding> findings, boolean markerWritten) {
            this.packageName = packageName;
            this.findings = Collections.unmodifiableList(new ArrayList<>(findings));
            this.markerWritten = markerWritten;
        }

        public String packageName() {
            return packageName;
        }

        public List<Finding> findings() {
            return findings;
        }

        public boolean tainted() {
            return !findings.isEmpty();
        }

        public List<Finding> findingsOf(FindingType type) {
            List<Finding> out = new ArrayList<>();
            for (Finding f : findings) {
                if (f.type() == type) {
                    out.add(f);
                }
            }
            return out;
        }

        /** True when this run wrote {@code overlay_tainted.json} into the game directory. */
        public boolean markerWritten() {
            return markerWritten;
        }

        @Override
        public String toString() {
            return "ContaminationReport{" + packageName + ", tainted=" + tainted() + ", findings=" + findings + "}";
        }
    }

    /** Result of isolating one tainted game. */
    public static final class IsolationResult {
        private final String packageName;
        private final Path quarantinedPath;

        IsolationResult(String packageName, Path quarantinedPath) {
            this.packageName = packageName;
            this.quarantinedPath = quarantinedPath;
        }

        public String packageName() {
            return packageName;
        }

        /** Directory the tainted layer was moved to inside {@code <dataDir>/quarantine/}. */
        public Path quarantinedPath() {
            return quarantinedPath;
        }

        @Override
        public String toString() {
            return "IsolationResult{" + packageName + " -> " + quarantinedPath + "}";
        }
    }

    /** Result of purifying (rebuilding) one game's writable layer. */
    public static final class PurifyResult {
        private final String packageName;
        private final Path freshRoot;
        private final int importedSaveFiles;
        private final Path quarantinedPath;

        PurifyResult(String packageName, Path freshRoot, int importedSaveFiles, Path quarantinedPath) {
            this.packageName = packageName;
            this.freshRoot = freshRoot;
            this.importedSaveFiles = importedSaveFiles;
            this.quarantinedPath = quarantinedPath;
        }

        public String packageName() {
            return packageName;
        }

        public Path freshRoot() {
            return freshRoot;
        }

        public int importedSaveFiles() {
            return importedSaveFiles;
        }

        /** Old layer moved to quarantine before rebuilding, or {@code null} if none existed. */
        public Path quarantinedPath() {
            return quarantinedPath;
        }

        @Override
        public String toString() {
            return "PurifyResult{" + packageName + ", freshRoot=" + freshRoot
                    + ", importedSaveFiles=" + importedSaveFiles + ", quarantined=" + quarantinedPath + "}";
        }
    }

    /** Paths of one game's sandbox directories. */
    public static final class GameSandbox {
        private final String packageName;
        private final Path root;
        private final Path overlay;
        private final Path prefix;
        private final Path cache;
        private final Path marker;

        GameSandbox(String packageName, Path root) {
            this.packageName = packageName;
            this.root = root;
            this.overlay = root.resolve(LayerType.OVERLAY.dirName());
            this.prefix = root.resolve(LayerType.PREFIX.dirName());
            this.cache = root.resolve(LayerType.CACHE.dirName());
            this.marker = root.resolve(MARKER_FILE);
        }

        public String packageName() {
            return packageName;
        }

        public Path root() {
            return root;
        }

        public Path overlay() {
            return overlay;
        }

        public Path prefix() {
            return prefix;
        }

        public Path cache() {
            return cache;
        }

        public Path taintMarker() {
            return marker;
        }

        public Path layer(LayerType type) {
            switch (type) {
                case PREFIX:
                    return prefix;
                case CACHE:
                    return cache;
                case OVERLAY:
                default:
                    return overlay;
            }
        }

        /** True when {@code overlay_tainted.json} exists in the game directory. */
        public boolean isTainted() {
            return Files.isRegularFile(marker, LinkOption.NOFOLLOW_LINKS);
        }
    }

    private final Path dataDir;
    private final Path baseDir;
    private final Path poolDir;
    private final Path overlaysDir;
    private final Path quarantineDir;

    public SandboxLayout(Path dataDir) {
        if (dataDir == null) {
            throw new IllegalArgumentException("dataDir must not be null");
        }
        this.dataDir = dataDir.toAbsolutePath().normalize();
        this.baseDir = this.dataDir.resolve("base");
        this.poolDir = this.dataDir.resolve("pool");
        this.overlaysDir = this.dataDir.resolve("overlays");
        this.quarantineDir = this.dataDir.resolve("quarantine");
    }

    /** Creates the layout directories and the read-only base marker. */
    public static SandboxLayout create(Path dataDir) throws IOException {
        SandboxLayout layout = new SandboxLayout(dataDir);
        Files.createDirectories(layout.baseDir);
        Files.createDirectories(layout.poolDir);
        Files.createDirectories(layout.overlaysDir);
        Files.createDirectories(layout.quarantineDir);
        Path marker = layout.baseDir.resolve(READONLY_MARKER);
        if (!Files.exists(marker)) {
            Files.write(marker, "read-only base layer\n".getBytes(StandardCharsets.UTF_8));
        }
        return layout;
    }

    public Path dataDir() {
        return dataDir;
    }

    /** Read-only base layer root ("ro image"). */
    public Path baseDir() {
        return baseDir;
    }

    /** Shared read-only pool root. */
    public Path poolDir() {
        return poolDir;
    }

    public Path overlaysDir() {
        return overlaysDir;
    }

    public Path quarantineDir() {
        return quarantineDir;
    }

    // ------------------------------------------------------------------ package & path validation

    /** Validates an Android-style package name; rejects traversal, slashes, empty and null. */
    public static void validatePackageName(String pkg) {
        if (pkg == null || !PACKAGE_NAME.matcher(pkg).matches()) {
            throw new IllegalArgumentException("invalid package name: " + pkg);
        }
    }

    /**
     * True when {@code relative} is a safe relative path: not null/empty, no NUL, no backslash,
     * not absolute, no drive letter, no {@code ..} segment.
     */
    public static boolean isSafeRelativePath(String relative) {
        if (relative == null || relative.isEmpty() || relative.indexOf('\0') >= 0) {
            return false;
        }
        if (relative.indexOf('\\') >= 0 || relative.startsWith("/") || DRIVE_PREFIX.matcher(relative).find()) {
            return false;
        }
        for (String seg : relative.split("/")) {
            if ("..".equals(seg)) {
                return false;
            }
        }
        return true;
    }

    /**
     * Zip-slip protection. Rejects null/blank, NUL bytes, backslashes, absolute paths, drive
     * letters, any {@code ..} path segment, and entries that collapse to nothing (e.g. ".").
     * Directory entries ending with '/' are allowed.
     */
    public static boolean isSafeZipEntry(String entryName) {
        if (entryName == null || entryName.trim().isEmpty() || entryName.indexOf('\0') >= 0) {
            return false;
        }
        if (entryName.indexOf('\\') >= 0 || entryName.startsWith("/") || DRIVE_PREFIX.matcher(entryName).find()) {
            return false;
        }
        boolean meaningful = false;
        for (String seg : entryName.split("/")) {
            if ("..".equals(seg)) {
                return false;
            }
            if (!seg.isEmpty() && !".".equals(seg)) {
                meaningful = true;
            }
        }
        return meaningful;
    }

    /**
     * Resolves a zip entry name under {@code root}, rejecting unsafe names and any result that
     * escapes {@code root} after normalization.
     */
    public static Path resolveZipTarget(Path root, String entryName) {
        if (root == null) {
            throw new IllegalArgumentException("root must not be null");
        }
        if (!isSafeZipEntry(entryName)) {
            throw new IllegalArgumentException("unsafe zip entry: " + entryName);
        }
        Path normalizedRoot = root.toAbsolutePath().normalize();
        Path target = normalizedRoot.resolve(entryName).normalize();
        if (!target.startsWith(normalizedRoot)) {
            throw new IllegalArgumentException("zip entry escapes root: " + entryName);
        }
        return target;
    }

    // ------------------------------------------------------------------ game sandbox paths

    /** Paths for {@code pkg} without creating anything. */
    public GameSandbox game(String pkg) {
        validatePackageName(pkg);
        return new GameSandbox(pkg, overlaysDir.resolve(pkg));
    }

    /** Creates the game's own overlay, prefix and cache directories and returns them. */
    public GameSandbox createGameDirs(String pkg) throws IOException {
        GameSandbox g = game(pkg);
        Files.createDirectories(g.overlay());
        Files.createDirectories(g.prefix());
        Files.createDirectories(g.cache());
        return g;
    }

    /** Resolves a path inside the game's writable layer dir after traversal validation. */
    public Path resolveWritable(String pkg, LayerType type, String relative) {
        if (!isSafeRelativePath(relative)) {
            throw new IllegalArgumentException("unsafe relative path: " + relative);
        }
        GameSandbox g = game(pkg);
        Path layer = g.layer(type);
        Path target = layer.resolve(relative).normalize();
        if (!target.startsWith(layer)) {
            throw new IllegalArgumentException("path escapes game layer: " + relative);
        }
        return target;
    }

    /** Resolves a read-only path in the base layer. */
    public Path resolveBase(String relative) {
        return resolveUnder(baseDir, relative);
    }

    /** Resolves a read-only path in the shared pool. */
    public Path resolvePool(String relative) {
        return resolveUnder(poolDir, relative);
    }

    private static Path resolveUnder(Path root, String relative) {
        if (!isSafeRelativePath(relative)) {
            throw new IllegalArgumentException("unsafe relative path: " + relative);
        }
        Path target = root.resolve(relative).normalize();
        if (!target.startsWith(root)) {
            throw new IllegalArgumentException("path escapes root: " + relative);
        }
        return target;
    }

    /** True only for paths inside one of the per-game writable directories. */
    public boolean isWritablePath(Path path) {
        if (path == null) {
            return false;
        }
        Path p = path.toAbsolutePath().normalize();
        if (p.startsWith(baseDir) || p.startsWith(poolDir)) {
            return false;
        }
        if (!p.startsWith(overlaysDir)) {
            return false;
        }
        Path rel = overlaysDir.relativize(p);
        // overlays/<pkg>/<overlay|prefix|cache>[/...]
        if (rel.getNameCount() < 2) {
            return false;
        }
        String second = rel.getName(1).toString();
        return LayerType.OVERLAY.dirName().equals(second)
                || LayerType.PREFIX.dirName().equals(second)
                || LayerType.CACHE.dirName().equals(second);
    }

    /** All game package directories currently present under overlays/. */
    public List<String> listGames() throws IOException {
        List<String> out = new ArrayList<>();
        if (!Files.isDirectory(overlaysDir)) {
            return out;
        }
        try (Stream<Path> list = Files.list(overlaysDir)) {
            list.forEach(p -> {
                if (Files.isDirectory(p, LinkOption.NOFOLLOW_LINKS)) {
                    out.add(p.getFileName().toString());
                }
            });
        }
        Collections.sort(out);
        return out;
    }

    // ------------------------------------------------------------------ contamination detection

    /**
     * Reconciles the writable layer against a baseline manifest (relative path → SHA-256) and
     * scans the game directory for symlinks and out-of-bounds paths. When any finding exists,
     * {@code overlay_tainted.json} is written atomically into the game directory.
     *
     * @param pkg            game package name
     * @param baselineHashes relative paths (inside the overlay dir) mapped to expected SHA-256 hex,
     *                       or {@code null}/empty for a scan-only check
     */
    public ContaminationReport detectContamination(String pkg, Map<String, String> baselineHashes) throws IOException {
        GameSandbox g = game(pkg);
        List<Finding> findings = new ArrayList<>();

        if (g.isTainted()) {
            findings.add(new Finding(FindingType.MARKER_PRESENT, MARKER_FILE, "previous contamination marker present"));
        }

        if (Files.isDirectory(g.root())) {
            // scan for symlinks anywhere in the game dir (could escape the writable layer).
            List<Path> entries = new ArrayList<>();
            try (Stream<Path> walk = Files.walk(g.root())) {
                walk.forEach(entries::add);
            }
            entries.sort(Comparator.naturalOrder());
            Path realRoot;
            try {
                realRoot = g.root().toRealPath();
            } catch (IOException e) {
                realRoot = g.root().toAbsolutePath().normalize();
            }
            for (Path p : entries) {
                if (Files.isSymbolicLink(p)) {
                    findings.add(new Finding(FindingType.SYMLINK, g.root().relativize(p).toString().replace('\\', '/'),
                            "symbolic link is not allowed in the game sandbox"));
                    continue;
                }
                if (Files.isRegularFile(p, LinkOption.NOFOLLOW_LINKS)) {
                    Path real;
                    try {
                        real = p.toRealPath();
                    } catch (IOException e) {
                        real = p.toAbsolutePath().normalize();
                    }
                    if (!real.startsWith(realRoot)) {
                        findings.add(new Finding(FindingType.OUT_OF_BOUNDS_PATH,
                                g.root().relativize(p).toString().replace('\\', '/'),
                                "resolved path escapes the game directory"));
                    }
                }
            }
        }

        if (baselineHashes != null) {
            for (Map.Entry<String, String> entry : baselineHashes.entrySet()) {
                String rel = entry.getKey();
                String expected = entry.getValue();
                if (!isSafeRelativePath(rel)) {
                    findings.add(new Finding(FindingType.OUT_OF_BOUNDS_PATH, String.valueOf(rel),
                            "baseline path is outside the game layer or uses traversal"));
                    continue;
                }
                Path target = g.overlay().resolve(rel.replace('\\', '/')).normalize();
                if (!target.startsWith(g.overlay())) {
                    findings.add(new Finding(FindingType.OUT_OF_BOUNDS_PATH, rel,
                            "baseline path escapes the writable layer"));
                    continue;
                }
                if (Files.isSymbolicLink(target)) {
                    findings.add(new Finding(FindingType.SYMLINK, rel, "baseline file is a symbolic link"));
                    continue;
                }
                if (!Files.isRegularFile(target, LinkOption.NOFOLLOW_LINKS)) {
                    findings.add(new Finding(FindingType.MISSING_FILE, rel, "baseline file is missing"));
                    continue;
                }
                String actual = sha256(target);
                if (expected == null || !expected.equalsIgnoreCase(actual)) {
                    findings.add(new Finding(FindingType.HASH_MISMATCH, rel,
                            "expected " + expected + " but was " + actual));
                }
            }
        }

        boolean tainted = !findings.isEmpty();
        boolean markerWritten = false;
        if (tainted) {
            writeTaintMarker(g, findings);
            markerWritten = true;
        }
        return new ContaminationReport(pkg, findings, markerWritten);
    }

    private static void writeTaintMarker(GameSandbox g, List<Finding> findings) throws IOException {
        Files.createDirectories(g.root());
        StringBuilder sb = new StringBuilder();
        StringBuilder reason = new StringBuilder();
        for (int i = 0; i < findings.size(); i++) {
            if (i > 0) {
                reason.append(';');
            }
            reason.append(findings.get(i).type());
        }
        sb.append("{\"package\":\"").append(jsonEscape(g.packageName()))
                .append("\",\"reason\":\"").append(jsonEscape(reason.toString()))
                .append("\",\"findings\":").append(findings.size())
                .append(",\"at\":").append(System.currentTimeMillis())
                .append("}\n");
        atomicWrite(g.taintMarker(), sb.toString().getBytes(StandardCharsets.UTF_8));
    }

    private static void atomicWrite(Path target, byte[] content) throws IOException {
        Path parent = target.getParent();
        if (parent != null) {
            Files.createDirectories(parent);
        }
        Path tmp = target.resolveSibling(target.getFileName().toString() + ".tmp");
        Files.write(tmp, content);
        try {
            Files.move(tmp, target, StandardCopyOption.REPLACE_EXISTING, StandardCopyOption.ATOMIC_MOVE);
        } catch (AtomicMoveNotSupportedException e) {
            Files.move(tmp, target, StandardCopyOption.REPLACE_EXISTING);
        }
    }

    // ------------------------------------------------------------------ isolate & purify

    /**
     * Isolates a tainted game: only that game's directory is moved into quarantine, all other
     * games remain untouched. The game has no writable layer until it is purified.
     */
    public IsolationResult isolateGame(String pkg) throws IOException {
        GameSandbox g = game(pkg);
        Files.createDirectories(quarantineDir);
        Path quarantined = null;
        if (Files.exists(g.root(), LinkOption.NOFOLLOW_LINKS)) {
            // make sure the contamination marker travels with the quarantined tree.
            if (!g.isTainted()) {
                writeTaintMarker(g, Collections.singletonList(
                        new Finding(FindingType.MARKER_PRESENT, MARKER_FILE, "isolated")));
            }
            quarantined = quarantineDir.resolve(pkg + "-" + System.currentTimeMillis());
            int suffix = 1;
            while (Files.exists(quarantined, LinkOption.NOFOLLOW_LINKS)) {
                quarantined = quarantineDir.resolve(pkg + "-" + System.currentTimeMillis() + "-" + suffix++);
            }
            moveTree(g.root(), quarantined);
        }
        return new IsolationResult(pkg, quarantined);
    }

    /**
     * Purifies a game by rebuilding its writable layer, prefix and cache from scratch and
     * re-importing saves that were kept elsewhere ({@code savesSourceDir}, outside the overlay
     * root). Any existing game directory is quarantined first. Returns the import count.
     *
     * @param pkg           game package name
     * @param savesSourceDir directory with saved games stored outside the sandbox (may be
     *                       {@code null} or missing when there are no saves)
     */
    public PurifyResult purifyGame(String pkg, Path savesSourceDir) throws IOException {
        GameSandbox g = game(pkg);
        if (savesSourceDir != null && Files.exists(savesSourceDir, LinkOption.NOFOLLOW_LINKS)) {
            Path saves = savesSourceDir.toAbsolutePath().normalize();
            if (saves.startsWith(overlaysDir) || saves.startsWith(dataDir) && !saves.startsWith(dataDir.resolve("saves"))) {
                throw new IllegalArgumentException("savesSourceDir must be stored outside the overlay sandbox: " + savesSourceDir);
            }
            if (Files.isSymbolicLink(saves) || !Files.isDirectory(saves, LinkOption.NOFOLLOW_LINKS)) {
                throw new IOException("savesSourceDir must be a plain directory: " + savesSourceDir);
            }
        }
        Path quarantined = null;
        if (Files.exists(g.root(), LinkOption.NOFOLLOW_LINKS)) {
            Files.createDirectories(quarantineDir);
            quarantined = quarantineDir.resolve(pkg + "-" + System.currentTimeMillis());
            int suffix = 1;
            while (Files.exists(quarantined, LinkOption.NOFOLLOW_LINKS)) {
                quarantined = quarantineDir.resolve(pkg + "-" + System.currentTimeMillis() + "-" + suffix++);
            }
            moveTree(g.root(), quarantined);
        }
        GameSandbox fresh = createGameDirs(pkg);
        int imported = 0;
        if (savesSourceDir != null && Files.exists(savesSourceDir, LinkOption.NOFOLLOW_LINKS)) {
            Path saves = savesSourceDir.toAbsolutePath().normalize();
            Path dst = fresh.overlay().resolve("saves");
            imported = copyTreeNoSymlinks(saves, dst);
        }
        return new PurifyResult(pkg, fresh.root(), imported, quarantined);
    }

    // ------------------------------------------------------------------ helpers

    private static void moveTree(Path src, Path dst) throws IOException {
        Path parent = dst.getParent();
        if (parent != null) {
            Files.createDirectories(parent);
        }
        try {
            Files.move(src, dst, StandardCopyOption.ATOMIC_MOVE);
        } catch (AtomicMoveNotSupportedException e) {
            Files.move(src, dst);
        }
    }

    /** Copies a plain directory tree; a symlink anywhere in the source is an error. Returns file count. */
    private static int copyTreeNoSymlinks(Path src, Path dst) throws IOException {
        if (Files.isSymbolicLink(src)) {
            throw new IOException("symbolic link not allowed: " + src);
        }
        int count = 0;
        if (Files.isDirectory(src, LinkOption.NOFOLLOW_LINKS)) {
            Files.createDirectories(dst);
            List<Path> children = new ArrayList<>();
            try (Stream<Path> list = Files.list(src)) {
                list.forEach(children::add);
            }
            children.sort(Comparator.naturalOrder());
            for (Path child : children) {
                count += copyTreeNoSymlinks(child, dst.resolve(child.getFileName().toString()));
            }
        } else if (Files.isRegularFile(src, LinkOption.NOFOLLOW_LINKS)) {
            Path parent = dst.getParent();
            if (parent != null) {
                Files.createDirectories(parent);
            }
            Files.copy(src, dst, StandardCopyOption.REPLACE_EXISTING);
            count++;
        }
        return count;
    }

    public static String sha256(Path file) throws IOException {
        MessageDigest digest;
        try {
            digest = MessageDigest.getInstance("SHA-256");
        } catch (NoSuchAlgorithmException e) {
            throw new IllegalStateException("SHA-256 not available", e);
        }
        byte[] buffer = new byte[8192];
        try (InputStream in = Files.newInputStream(file)) {
            int read;
            while ((read = in.read(buffer)) != -1) {
                digest.update(buffer, 0, read);
            }
        }
        byte[] hash = digest.digest();
        StringBuilder sb = new StringBuilder(hash.length * 2);
        for (byte b : hash) {
            sb.append(HEX[(b >> 4) & 0xF]).append(HEX[b & 0xF]);
        }
        return sb.toString();
    }

    private static String jsonEscape(String s) {
        if (s == null) {
            return "";
        }
        StringBuilder sb = new StringBuilder(s.length() + 8);
        for (int i = 0; i < s.length(); i++) {
            char c = s.charAt(i);
            switch (c) {
                case '"':
                    sb.append("\\\"");
                    break;
                case '\\':
                    sb.append("\\\\");
                    break;
                case '\n':
                    sb.append("\\n");
                    break;
                case '\r':
                    sb.append("\\r");
                    break;
                case '\t':
                    sb.append("\\t");
                    break;
                default:
                    if (c < 0x20) {
                        sb.append(String.format("\\u%04x", (int) c));
                    } else {
                        sb.append(c);
                    }
            }
        }
        return sb.toString();
    }
}
