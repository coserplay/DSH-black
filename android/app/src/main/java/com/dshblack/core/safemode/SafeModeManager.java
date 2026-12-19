package com.dshblack.core.safemode;

import java.io.IOException;
import java.io.UncheckedIOException;
import java.nio.ByteBuffer;
import java.nio.channels.FileChannel;
import java.nio.charset.StandardCharsets;
import java.nio.file.AtomicMoveNotSupportedException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardCopyOption;
import java.nio.file.StandardOpenOption;
import java.util.List;
import java.util.zip.CRC32;

/**
 * Crash-safe safe-mode state machine (S10 / A12).
 *
 * <p>Pure Java on purpose: no android.* imports, so every rule can be verified with plain JUnit
 * on the JVM. The Android layer only feeds it the state file path under {@code filesDir}.</p>
 *
 * <p>Persisted state lives in a single text file that is written atomically
 * (temp file + fsync + atomic rename + best-effort directory fsync) and carries a CRC32 trailer.
 * A torn, truncated or otherwise corrupt file is detected, quarantined as {@code *.corrupt}
 * and replaced by a fresh default state instead of crashing the app.</p>
 *
 * <p>Rules:</p>
 * <ul>
 *   <li>{@link #onProcessStart()} records that a boot attempt began ({@code inBoot=true}).
 *       If the process dies before {@link #markHealthy()} is called, the next start counts that
 *       boot as an abnormal start.</li>
 *   <li>After {@code crashThreshold} consecutive abnormal starts (default 2) the next start enters
 *       safe mode automatically.</li>
 *   <li>If a boot that started <em>in safe mode</em> crashes again, {@link StartupDecision#recoveryShell()}
 *       is set: safe mode itself is unstable and the caller must fall back to the RecoveryShell.</li>
 *   <li>Safe mode persists across restarts until {@link #exitSafeMode()} is called explicitly.</li>
 *   <li>The watchdog is a separate process in production; here it is modelled as
 *       {@link #recordHealthPing(long)} + {@link #watchdogTick(long)}. When the main process stops
 *       pinging for longer than the watchdog timeout, the tick persists safe mode.</li>
 * </ul>
 */
public final class SafeModeManager {

    /** Consecutive abnormal starts required before safe mode is entered. */
    public static final int DEFAULT_CRASH_THRESHOLD = 2;

    /** Watchdog silence budget before the main process is considered hung. */
    public static final long DEFAULT_WATCHDOG_TIMEOUT_MS = 10_000L;

    private static final int FORMAT_VERSION = 1;

    private final Path stateFile;
    private final int crashThreshold;
    private final long watchdogTimeoutMs;

    public SafeModeManager(Path stateFile) {
        this(stateFile, DEFAULT_CRASH_THRESHOLD, DEFAULT_WATCHDOG_TIMEOUT_MS);
    }

    public SafeModeManager(Path stateFile, int crashThreshold, long watchdogTimeoutMs) {
        if (stateFile == null) {
            throw new IllegalArgumentException("stateFile must not be null");
        }
        if (crashThreshold < 1) {
            throw new IllegalArgumentException("crashThreshold must be >= 1");
        }
        if (watchdogTimeoutMs < 1L) {
            throw new IllegalArgumentException("watchdogTimeoutMs must be >= 1");
        }
        this.stateFile = stateFile;
        this.crashThreshold = crashThreshold;
        this.watchdogTimeoutMs = watchdogTimeoutMs;
    }

    // ------------------------------------------------------------------ public API

    /**
     * Must be called once at process start, before anything heavy happens.
     */
    public synchronized StartupDecision onProcessStart() {
        ReadResult rr = readStateInternal();
        State prev = rr.state;

        boolean previousBootCrashed = prev.inBoot;
        int crashCount = prev.crashCount + (previousBootCrashed ? 1 : 0);
        boolean recoveryShell = previousBootCrashed && prev.safeMode;
        boolean enterSafeMode = prev.safeMode || recoveryShell || crashCount >= crashThreshold;

        State now = new State();
        now.safeMode = enterSafeMode;
        now.crashCount = crashCount;
        now.inBoot = true;
        now.lastPingMs = prev.lastPingMs;
        now.lastStartMs = System.currentTimeMillis();

        String reason;
        if (recoveryShell) {
            reason = "safe-mode-crash";
        } else if (enterSafeMode && !prev.safeMode) {
            reason = "consecutive-crash";
        } else if (prev.safeMode) {
            reason = prev.lastReason.isEmpty() ? "safe-mode-active" : prev.lastReason;
        } else if (previousBootCrashed) {
            reason = "previous-boot-crashed";
        } else {
            reason = "normal";
        }
        now.lastReason = reason;

        writeState(now);
        return new StartupDecision(enterSafeMode, recoveryShell, crashCount, previousBootCrashed, rr.corrupt, reason);
    }

    /**
     * Marks the current boot as healthy (first frame rendered). Resets the consecutive-abnormal
     * counter but never clears safe mode itself.
     */
    public synchronized void markHealthy() {
        ReadResult rr = readStateInternal();
        State s = rr.state;
        s.crashCount = 0;
        s.inBoot = false;
        s.lastReason = s.safeMode ? "safe-mode-running" : "healthy";
        writeState(s);
    }

    /**
     * Records an abnormal start that was observed while the process is alive (for example a
     * startup that overran its budget). Returns {@code true} when safe mode is now active.
     */
    public synchronized boolean recordAbnormalStart(String reason) {
        ReadResult rr = readStateInternal();
        State s = rr.state;
        s.crashCount = s.crashCount + 1;
        s.inBoot = false;
        s.lastReason = (reason == null || reason.isEmpty()) ? "abnormal-start" : reason;
        if (s.crashCount >= crashThreshold) {
            s.safeMode = true;
        }
        writeState(s);
        return s.safeMode;
    }

    /** Convenience for a boot that missed its first-frame budget. */
    public synchronized boolean recordStartupTimeout() {
        return recordAbnormalStart("startup-timeout");
    }

    /** Explicit (manual) entry into safe mode, persisted immediately. */
    public synchronized boolean enterSafeMode(String reason) {
        ReadResult rr = readStateInternal();
        State s = rr.state;
        s.safeMode = true;
        s.lastReason = (reason == null || reason.isEmpty()) ? "manual" : reason;
        writeState(s);
        return true;
    }

    /** Explicit exit from safe mode; also clears the abnormal-start counter. */
    public synchronized boolean exitSafeMode() {
        ReadResult rr = readStateInternal();
        State s = rr.state;
        s.safeMode = false;
        s.crashCount = 0;
        s.inBoot = false;
        s.lastReason = "exited-safe-mode";
        writeState(s);
        return true;
    }

    public synchronized boolean isInSafeMode() {
        return readState().safeMode;
    }

    /** Read-only snapshot of the persisted state (never writes). */
    public synchronized State readState() {
        ReadResult rr = readStateInternal();
        return rr.state.copy();
    }

    public int crashThreshold() {
        return crashThreshold;
    }

    public long watchdogTimeoutMs() {
        return watchdogTimeoutMs;
    }

    public Path stateFile() {
        return stateFile;
    }

    // ------------------------------------------------------------------ watchdog

    /** Called by the main process on its health loop (or first frame). */
    public synchronized void recordHealthPing(long nowMs) {
        State s = readStateInternal().state;
        s.lastPingMs = nowMs;
        writeState(s);
    }

    /**
     * One watchdog tick. When the last health ping is older than the watchdog timeout the main
     * process is considered hung and safe mode is forced and persisted. Safe mode is never
     * exited by the watchdog.
     */
    public synchronized WatchdogVerdict watchdogTick(long nowMs) {
        State s = readStateInternal().state;
        long silentMs = s.lastPingMs > 0L ? Math.max(0L, nowMs - s.lastPingMs) : 0L;
        boolean timedOut = s.lastPingMs > 0L && silentMs > watchdogTimeoutMs;
        boolean forcedNow = false;
        String reason = "";
        if (timedOut && !s.safeMode) {
            s.safeMode = true;
            s.lastReason = "watchdog-timeout";
            writeState(s);
            forcedNow = true;
            reason = "watchdog-timeout";
        } else if (timedOut && s.safeMode) {
            reason = "watchdog-timeout-already-safe";
        }
        return new WatchdogVerdict(forcedNow, s.safeMode, silentMs, reason);
    }

    // ------------------------------------------------------------------ persistence

    private ReadResult readStateInternal() {
        if (!Files.exists(stateFile)) {
            return new ReadResult(new State(), false);
        }
        try {
            List<String> lines = Files.readAllLines(stateFile, StandardCharsets.UTF_8);
            Parsed parsed = parse(lines);
            if (parsed == null) {
                quarantineCorrupt();
                return new ReadResult(new State(), true);
            }
            return new ReadResult(parsed.state, false);
        } catch (IOException | RuntimeException e) {
            quarantineCorrupt();
            return new ReadResult(new State(), true);
        }
    }

    private void quarantineCorrupt() {
        try {
            Path target = stateFile.resolveSibling(stateFile.getFileName().toString() + ".corrupt");
            Files.move(stateFile, target, StandardCopyOption.REPLACE_EXISTING);
        } catch (IOException | RuntimeException ignored) {
            // Best effort only; the fresh state is still written on the next persist.
        }
    }

    private static final class Parsed {
        final State state;

        Parsed(State state) {
            this.state = state;
        }
    }

    private static Parsed parse(List<String> lines) {
        if (lines.isEmpty()) {
            return null;
        }
        int crcIndex = -1;
        for (int i = lines.size() - 1; i >= 0; i--) {
            if (!lines.get(i).trim().isEmpty()) {
                crcIndex = i;
                break;
            }
        }
        if (crcIndex < 0) {
            return null;
        }
        String crcLine = lines.get(crcIndex).trim();
        if (!crcLine.startsWith("crc=")) {
            return null;
        }
        String expectedCrc = crcLine.substring("crc=".length()).trim();
        StringBuilder body = new StringBuilder();
        for (int i = 0; i < crcIndex; i++) {
            body.append(lines.get(i)).append('\n');
        }
        if (!crcHex(body.toString()).equalsIgnoreCase(expectedCrc)) {
            return null;
        }
        State s = new State();
        int version = 0;
        try {
            for (int i = 0; i < crcIndex; i++) {
                String line = lines.get(i);
                if (line.isEmpty()) {
                    continue;
                }
                int eq = line.indexOf('=');
                if (eq <= 0) {
                    return null;
                }
                String key = line.substring(0, eq);
                String value = line.substring(eq + 1);
                switch (key) {
                    case "version":
                        version = Integer.parseInt(value);
                        break;
                    case "safeMode":
                        s.safeMode = parseBoolean(value);
                        break;
                    case "crashCount":
                        s.crashCount = Integer.parseInt(value);
                        break;
                    case "inBoot":
                        s.inBoot = parseBoolean(value);
                        break;
                    case "lastReason":
                        s.lastReason = value;
                        break;
                    case "lastPingMs":
                        s.lastPingMs = Long.parseLong(value);
                        break;
                    case "lastStartMs":
                        s.lastStartMs = Long.parseLong(value);
                        break;
                    default:
                        // Unknown keys from a newer format are ignored on purpose.
                        break;
                }
            }
        } catch (NumberFormatException e) {
            return null;
        }
        if (version != FORMAT_VERSION) {
            return null;
        }
        if (s.crashCount < 0) {
            return null;
        }
        return new Parsed(s);
    }

    private static boolean parseBoolean(String value) {
        if ("true".equals(value)) {
            return true;
        }
        if ("false".equals(value)) {
            return false;
        }
        throw new NumberFormatException("not a boolean: " + value);
    }

    private static String serialize(State s) {
        String body = "version=" + FORMAT_VERSION + '\n'
                + "safeMode=" + s.safeMode + '\n'
                + "crashCount=" + s.crashCount + '\n'
                + "inBoot=" + s.inBoot + '\n'
                + "lastReason=" + sanitize(s.lastReason) + '\n'
                + "lastPingMs=" + s.lastPingMs + '\n'
                + "lastStartMs=" + s.lastStartMs + '\n';
        return body + "crc=" + crcHex(body) + '\n';
    }

    private static String sanitize(String value) {
        if (value == null) {
            return "";
        }
        return value.replace('\n', ' ').replace('\r', ' ');
    }

    private static String crcHex(String body) {
        CRC32 crc = new CRC32();
        crc.update(body.getBytes(StandardCharsets.UTF_8));
        return Long.toHexString(crc.getValue());
    }

    private void writeState(State s) {
        try {
            Path absolute = stateFile.toAbsolutePath();
            Path parent = absolute.getParent();
            if (parent != null) {
                Files.createDirectories(parent);
            }
            Path tmp = absolute.resolveSibling(absolute.getFileName().toString() + ".tmp");
            byte[] content = serialize(s).getBytes(StandardCharsets.UTF_8);
            try (FileChannel ch = FileChannel.open(tmp,
                    StandardOpenOption.CREATE, StandardOpenOption.TRUNCATE_EXISTING, StandardOpenOption.WRITE)) {
                ByteBuffer buf = ByteBuffer.wrap(content);
                while (buf.hasRemaining()) {
                    ch.write(buf);
                }
                ch.force(true);
            }
            try {
                Files.move(tmp, absolute, StandardCopyOption.ATOMIC_MOVE, StandardCopyOption.REPLACE_EXISTING);
            } catch (AtomicMoveNotSupportedException e) {
                Files.move(tmp, absolute, StandardCopyOption.REPLACE_EXISTING);
            }
            if (parent != null) {
                try (FileChannel dir = FileChannel.open(parent, StandardOpenOption.READ)) {
                    dir.force(true);
                } catch (IOException | RuntimeException ignored) {
                    // Directory fsync is not supported on every filesystem; rename is still atomic.
                }
            }
        } catch (IOException e) {
            throw new UncheckedIOException("cannot persist safe-mode state: " + stateFile, e);
        }
    }

    private static final class ReadResult {
        final State state;
        final boolean corrupt;

        ReadResult(State state, boolean corrupt) {
            this.state = state;
            this.corrupt = corrupt;
        }
    }

    // ------------------------------------------------------------------ value types

    /** Immutable view of the persisted state. */
    public static final class State {
        boolean safeMode;
        int crashCount;
        boolean inBoot;
        String lastReason = "";
        long lastPingMs;
        long lastStartMs;

        State copy() {
            State c = new State();
            c.safeMode = safeMode;
            c.crashCount = crashCount;
            c.inBoot = inBoot;
            c.lastReason = lastReason;
            c.lastPingMs = lastPingMs;
            c.lastStartMs = lastStartMs;
            return c;
        }

        public boolean isSafeMode() {
            return safeMode;
        }

        public int crashCount() {
            return crashCount;
        }

        public boolean isInBoot() {
            return inBoot;
        }

        public String lastReason() {
            return lastReason;
        }

        public long lastPingMs() {
            return lastPingMs;
        }

        public long lastStartMs() {
            return lastStartMs;
        }

        @Override
        public String toString() {
            return "State{safeMode=" + safeMode + ", crashCount=" + crashCount + ", inBoot=" + inBoot
                    + ", lastReason='" + lastReason + "', lastPingMs=" + lastPingMs + "}";
        }
    }

    /** Result of {@link #onProcessStart()}. */
    public static final class StartupDecision {
        private final boolean enterSafeMode;
        private final boolean recoveryShell;
        private final int crashCount;
        private final boolean previousBootCrashed;
        private final boolean stateCorrupt;
        private final String reason;

        StartupDecision(boolean enterSafeMode, boolean recoveryShell, int crashCount,
                        boolean previousBootCrashed, boolean stateCorrupt, String reason) {
            this.enterSafeMode = enterSafeMode;
            this.recoveryShell = recoveryShell;
            this.crashCount = crashCount;
            this.previousBootCrashed = previousBootCrashed;
            this.stateCorrupt = stateCorrupt;
            this.reason = reason;
        }

        public boolean enterSafeMode() {
            return enterSafeMode;
        }

        /** True when the previous boot started in safe mode and still crashed. */
        public boolean recoveryShell() {
            return recoveryShell;
        }

        public int crashCount() {
            return crashCount;
        }

        public boolean previousBootCrashed() {
            return previousBootCrashed;
        }

        /** True when the persisted state had to be reset because it was unreadable/corrupt. */
        public boolean stateCorrupt() {
            return stateCorrupt;
        }

        public String reason() {
            return reason;
        }

        @Override
        public String toString() {
            return "StartupDecision{enterSafeMode=" + enterSafeMode + ", recoveryShell=" + recoveryShell
                    + ", crashCount=" + crashCount + ", previousBootCrashed=" + previousBootCrashed
                    + ", stateCorrupt=" + stateCorrupt + ", reason='" + reason + "'}";
        }
    }

    /** Result of one {@link #watchdogTick(long)}. */
    public static final class WatchdogVerdict {
        private final boolean forcedNow;
        private final boolean safeModeActive;
        private final long silentMs;
        private final String reason;

        WatchdogVerdict(boolean forcedNow, boolean safeModeActive, long silentMs, String reason) {
            this.forcedNow = forcedNow;
            this.safeModeActive = safeModeActive;
            this.silentMs = silentMs;
            this.reason = reason;
        }

        /** True when this tick is what switched safe mode on. */
        public boolean forcedNow() {
            return forcedNow;
        }

        public boolean safeModeActive() {
            return safeModeActive;
        }

        public long silentMs() {
            return silentMs;
        }

        public String reason() {
            return reason;
        }

        @Override
        public String toString() {
            return "WatchdogVerdict{forcedNow=" + forcedNow + ", safeModeActive=" + safeModeActive
                    + ", silentMs=" + silentMs + ", reason='" + reason + "'}";
        }
    }
}
