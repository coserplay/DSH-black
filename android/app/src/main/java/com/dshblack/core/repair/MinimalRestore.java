package com.dshblack.core.repair;

import java.io.File;
import java.io.IOException;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.LinkOption;
import java.nio.file.Path;
import java.nio.file.StandardCopyOption;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.Comparator;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.stream.Stream;

/**
 * {@code MinimalRestore} — data-preserving overwrite reinstall ({@code :minimal} process in the
 * recovery chain, S10 / A9).
 *
 * <p>Pure Java (no android.* imports), operates on plain directories so it can be unit-tested on
 * the JVM with temporary folders.</p>
 *
 * <p>Steps, in order ({@link #STEPS}):</p>
 * <ol>
 *   <li>{@code backup} — snapshot every preserved path (saves, credentials, memory, ...) into a
 *       staging area outside the app root, with a SHA-256 manifest. If the backup fails the run
 *       aborts before anything is touched.</li>
 *   <li>{@code wipe} — clear the app root (engine, plugins, cache, config, old data).</li>
 *   <li>{@code reinstall} — copy the fresh payload over the app root.</li>
 *   <li>{@code restore} — copy the staged preserved paths back into the app root (this also
 *       happens when reinstall failed, so user data is never left only in staging).</li>
 *   <li>{@code verify} — every preserved file must exist again and its SHA-256 must match the
 *       manifest taken at backup time.</li>
 * </ol>
 */
public final class MinimalRestore {

    /** Ordered step names of a run. */
    public static final List<String> STEPS = Collections.unmodifiableList(
            Arrays.asList("backup", "wipe", "reinstall", "restore", "verify"));

    private static final String STAGING_FILES = "files";
    private static final String STAGING_MANIFEST = "backup_manifest.txt";

    /** Directory layout for a restore run. */
    public static final class Config {
        private final Path appRoot;
        private final Path payloadRoot;
        private final Path stagingRoot;
        private final List<String> preservedPaths;

        private Config(Path appRoot, Path payloadRoot, Path stagingRoot, List<String> preservedPaths) {
            this.appRoot = appRoot;
            this.payloadRoot = payloadRoot;
            this.stagingRoot = stagingRoot;
            this.preservedPaths = Collections.unmodifiableList(new ArrayList<>(preservedPaths));
        }

        public static Builder builder(Path appRoot, Path payloadRoot, Path stagingRoot) {
            return new Builder(appRoot, payloadRoot, stagingRoot);
        }

        public Path appRoot() {
            return appRoot;
        }

        public Path payloadRoot() {
            return payloadRoot;
        }

        public Path stagingRoot() {
            return stagingRoot;
        }

        public List<String> preservedPaths() {
            return preservedPaths;
        }

        public static final class Builder {
            private final Path appRoot;
            private final Path payloadRoot;
            private final Path stagingRoot;
            private final List<String> preservedPaths = new ArrayList<>();

            private Builder(Path appRoot, Path payloadRoot, Path stagingRoot) {
                this.appRoot = appRoot;
                this.payloadRoot = payloadRoot;
                this.stagingRoot = stagingRoot;
            }

            /** Adds app-root-relative paths that must survive the reinstall. */
            public Builder preserve(String... relativePaths) {
                if (relativePaths != null) {
                    for (String rel : relativePaths) {
                        if (rel != null) {
                            preservedPaths.add(rel);
                        }
                    }
                }
                return this;
            }

            public Config build() {
                if (appRoot == null || payloadRoot == null || stagingRoot == null) {
                    throw new IllegalArgumentException("appRoot, payloadRoot and stagingRoot must not be null");
                }
                Path app = appRoot.toAbsolutePath().normalize();
                Path payload = payloadRoot.toAbsolutePath().normalize();
                Path staging = stagingRoot.toAbsolutePath().normalize();
                if (staging.startsWith(app)) {
                    throw new IllegalArgumentException("stagingRoot must be outside appRoot");
                }
                if (payload.startsWith(app)) {
                    throw new IllegalArgumentException("payloadRoot must be outside appRoot");
                }
                for (String rel : preservedPaths) {
                    Path p = app.resolve(rel.replace('\\', '/')).normalize();
                    if (rel.trim().isEmpty() || p.equals(app) || !p.startsWith(app)) {
                        throw new IllegalArgumentException("unsafe preserved path: " + rel);
                    }
                }
                return new Config(app, payload, staging, preservedPaths);
            }
        }
    }

    /** Outcome of one restore run. */
    public static final class Result {
        private final boolean ok;
        private final List<String> steps;
        private final List<String> errors;
        private final Map<String, String> manifest;

        Result(boolean ok, List<String> steps, List<String> errors, Map<String, String> manifest) {
            this.ok = ok;
            this.steps = Collections.unmodifiableList(new ArrayList<>(steps));
            this.errors = Collections.unmodifiableList(new ArrayList<>(errors));
            this.manifest = Collections.unmodifiableMap(new LinkedHashMap<>(manifest));
        }

        public boolean ok() {
            return ok;
        }

        /** Steps that were attempted, in order. */
        public List<String> steps() {
            return steps;
        }

        public List<String> errors() {
            return errors;
        }

        /** SHA-256 of every preserved file, keyed by app-root-relative path. */
        public Map<String, String> manifest() {
            return manifest;
        }

        public String summary() {
            String s = "ok=" + ok + ", steps=" + steps;
            if (!errors.isEmpty()) {
                s += ", errors=" + errors;
            }
            return s;
        }

        @Override
        public String toString() {
            return "MinimalRestore.Result{" + summary() + "}";
        }
    }

    private final Config config;

    public MinimalRestore(Config config) {
        if (config == null) {
            throw new IllegalArgumentException("config must not be null");
        }
        this.config = config;
    }

    public Config config() {
        return config;
    }

    public Result run() {
        final Path appRoot = config.appRoot().toAbsolutePath().normalize();
        final Path payloadRoot = config.payloadRoot().toAbsolutePath().normalize();
        final Path stagingRoot = config.stagingRoot().toAbsolutePath().normalize();
        final Path backupFiles = stagingRoot.resolve(STAGING_FILES);

        final List<String> steps = new ArrayList<>();
        final List<String> errors = new ArrayList<>();
        final Map<String, String> manifest = new LinkedHashMap<>();

        // 1. backup ------------------------------------------------------------
        steps.add("backup");
        try {
            deleteTreeIfExists(stagingRoot);
            Files.createDirectories(backupFiles);
            for (String rel : config.preservedPaths()) {
                Path src = appRoot.resolve(rel.replace('\\', '/')).normalize();
                if (src.equals(appRoot) || !src.startsWith(appRoot)) {
                    throw new IOException("unsafe preserved path: " + rel);
                }
                if (!Files.exists(src, LinkOption.NOFOLLOW_LINKS)) {
                    continue;
                }
                Path dst = backupFiles.resolve(rel.replace('\\', '/')).normalize();
                copyTreeWithHashes(src, dst, manifest, rel.replace('\\', '/'));
            }
            writeManifest(stagingRoot.resolve(STAGING_MANIFEST), manifest);
        } catch (IOException | RuntimeException e) {
            errors.add("backup: " + describe(e));
            return new Result(false, steps, errors, manifest);
        }

        // 2. wipe --------------------------------------------------------------
        steps.add("wipe");
        boolean wipeOk = true;
        try {
            wipeChildren(appRoot);
        } catch (IOException | RuntimeException e) {
            wipeOk = false;
            errors.add("wipe: " + describe(e));
        }

        // 3. reinstall ---------------------------------------------------------
        steps.add("reinstall");
        boolean reinstallOk = true;
        try {
            if (!Files.isDirectory(payloadRoot)) {
                throw new IOException("payload missing: " + payloadRoot);
            }
            Files.createDirectories(appRoot);
            copyTreeRaw(payloadRoot, appRoot);
        } catch (IOException | RuntimeException e) {
            reinstallOk = false;
            errors.add("reinstall: " + describe(e));
        }

        // 4. restore (always attempted once backup succeeded) --------------------
        steps.add("restore");
        boolean restoreOk = true;
        try {
            for (String rel : config.preservedPaths()) {
                Path staged = backupFiles.resolve(rel.replace('\\', '/')).normalize();
                if (!Files.exists(staged, LinkOption.NOFOLLOW_LINKS)) {
                    continue;
                }
                Path dst = appRoot.resolve(rel.replace('\\', '/')).normalize();
                if (Files.exists(dst, LinkOption.NOFOLLOW_LINKS)) {
                    deleteTree(dst);
                }
                Files.createDirectories(dst.getParent());
                copyTreeRaw(staged, dst);
            }
        } catch (IOException | RuntimeException e) {
            restoreOk = false;
            errors.add("restore: " + describe(e));
        }

        // 5. verify ------------------------------------------------------------
        steps.add("verify");
        boolean verifyOk = true;
        try {
            for (Map.Entry<String, String> entry : manifest.entrySet()) {
                Path file = appRoot.resolve(entry.getKey()).normalize();
                if (!Files.isRegularFile(file)) {
                    verifyOk = false;
                    errors.add("verify: missing preserved file " + entry.getKey());
                    continue;
                }
                String actual = sha256File(file);
                if (!actual.equalsIgnoreCase(entry.getValue())) {
                    verifyOk = false;
                    errors.add("verify: hash mismatch for " + entry.getKey());
                }
            }
        } catch (IOException | RuntimeException e) {
            verifyOk = false;
            errors.add("verify: " + describe(e));
        }

        boolean ok = wipeOk && reinstallOk && restoreOk && verifyOk && errors.isEmpty();
        return new Result(ok, steps, errors, manifest);
    }

    // ------------------------------------------------------------------ file helpers

    private static void wipeChildren(Path appRoot) throws IOException {
        if (!Files.exists(appRoot, LinkOption.NOFOLLOW_LINKS)) {
            Files.createDirectories(appRoot);
            return;
        }
        try (Stream<Path> children = Files.list(appRoot)) {
            List<Path> list = new ArrayList<>();
            children.forEach(list::add);
            for (Path child : list) {
                deleteTree(child);
            }
        }
    }

    static void deleteTreeIfExists(Path root) throws IOException {
        if (!Files.exists(root, LinkOption.NOFOLLOW_LINKS)) {
            return;
        }
        deleteTree(root);
    }

    static void deleteTree(Path root) throws IOException {
        if (Files.isSymbolicLink(root)) {
            Files.deleteIfExists(root);
            return;
        }
        if (!Files.exists(root, LinkOption.NOFOLLOW_LINKS)) {
            return;
        }
        if (!Files.isDirectory(root, LinkOption.NOFOLLOW_LINKS)) {
            Files.deleteIfExists(root);
            return;
        }
        List<Path> paths = new ArrayList<>();
        try (Stream<Path> walk = Files.walk(root)) {
            walk.forEach(paths::add);
        }
        paths.sort(Comparator.reverseOrder());
        for (Path p : paths) {
            Files.deleteIfExists(p);
        }
    }

    /** Copies a file or directory tree, skipping symbolic links. */
    static void copyTreeRaw(Path src, Path dst) throws IOException {
        if (Files.isSymbolicLink(src)) {
            return;
        }
        if (Files.isDirectory(src, LinkOption.NOFOLLOW_LINKS)) {
            Files.createDirectories(dst);
            List<Path> children = new ArrayList<>();
            try (Stream<Path> list = Files.list(src)) {
                list.forEach(children::add);
            }
            children.sort(Comparator.naturalOrder());
            for (Path child : children) {
                copyTreeRaw(child, dst.resolve(child.getFileName().toString()));
            }
        } else if (Files.isRegularFile(src, LinkOption.NOFOLLOW_LINKS)) {
            Path parent = dst.getParent();
            if (parent != null) {
                Files.createDirectories(parent);
            }
            Files.copy(src, dst, StandardCopyOption.REPLACE_EXISTING);
        }
    }

    private static void copyTreeWithHashes(Path src, Path dst, Map<String, String> manifest,
                                           String prefix) throws IOException {
        if (Files.isSymbolicLink(src)) {
            return;
        }
        if (Files.isDirectory(src, LinkOption.NOFOLLOW_LINKS)) {
            Files.createDirectories(dst);
            List<Path> children = new ArrayList<>();
            try (Stream<Path> list = Files.list(src)) {
                list.forEach(children::add);
            }
            children.sort(Comparator.naturalOrder());
            for (Path child : children) {
                String name = child.getFileName().toString();
                copyTreeWithHashes(child, dst.resolve(name), manifest, prefix + "/" + name);
            }
        } else if (Files.isRegularFile(src, LinkOption.NOFOLLOW_LINKS)) {
            Path parent = dst.getParent();
            if (parent != null) {
                Files.createDirectories(parent);
            }
            Files.copy(src, dst, StandardCopyOption.REPLACE_EXISTING);
            manifest.put(prefix, sha256File(dst));
        }
    }

    private static void writeManifest(Path manifestFile, Map<String, String> manifest) throws IOException {
        StringBuilder sb = new StringBuilder();
        for (Map.Entry<String, String> entry : manifest.entrySet()) {
            sb.append(entry.getValue()).append("  ").append(entry.getKey()).append('\n');
        }
        Path parent = manifestFile.getParent();
        if (parent != null) {
            Files.createDirectories(parent);
        }
        Files.write(manifestFile, sb.toString().getBytes(StandardCharsets.UTF_8));
    }

    static String sha256File(Path file) throws IOException {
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
        return hex(digest.digest());
    }

    private static String hex(byte[] bytes) {
        StringBuilder sb = new StringBuilder(bytes.length * 2);
        for (byte b : bytes) {
            sb.append(Character.forDigit((b >> 4) & 0xF, 16));
            sb.append(Character.forDigit(b & 0xF, 16));
        }
        return sb.toString();
    }

    private static String describe(Throwable t) {
        String name = t.getClass().getSimpleName();
        String msg = t.getMessage();
        return (msg == null || msg.isEmpty()) ? name : name + ": " + msg;
    }
}
