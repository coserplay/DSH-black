package com.dshblack.core.plugins;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertTrue;

import java.util.Set;

import org.junit.Test;

/**
 * S10 acceptance A7: PluginGuard implements the nine "no" checks and returns a structured
 * violation list; every rule has a dedicated failing case and a passing baseline.
 */
public class PluginGuardTest {

    private static PluginGuard.PluginDescriptor.Builder valid() {
        return PluginGuard.PluginDescriptor.builder("com.example.hello");
    }

    private static void assertViolation(PluginGuard.Report report, PluginGuard.Rule rule, String code) {
        assertFalse("report should not allow plugin when " + code + " is present", report.allowed());
        assertTrue("expected rule " + rule + " to fail, got " + report.violations(),
                report.hasViolation(rule));
        assertFalse("expected rule " + rule + " to be failed", report.rulePassed(rule));
        assertTrue("expected violation code " + code + " in " + report.violationCodes(),
                report.violationCodes().contains(code));
        for (PluginGuard.Violation v : report.violationsFor(rule)) {
            if (code.equals(v.code())) {
                assertFalse(v.message().isEmpty());
                return;
            }
        }
        throw new AssertionError("missing violation " + code + " for " + rule);
    }

    @Test
    public void validPluginPassesAllNineRules() {
        PluginGuard.HostPolicy policy = PluginGuard.HostPolicy.defaults();
        PluginGuard.Report report = PluginGuard.evaluate(valid().build(), policy);

        assertTrue("default plugin must pass: " + report.violations(), report.allowed());
        assertTrue(report.violations().isEmpty());
        assertEquals(9, PluginGuard.Rule.values().length);
        assertEquals(9, report.passedRules().size());
        for (PluginGuard.Rule rule : PluginGuard.Rule.values()) {
            assertTrue(rule.title().length() > 0);
            assertTrue(rule.number() >= 1 && rule.number() <= 9);
            assertTrue("rule should pass: " + rule, report.rulePassed(rule));
        }
        assertEquals("com.example.hello", report.pluginId());
    }

    @Test
    public void validUiPluginWithIsolatedThreadAndBudgetPasses() {
        PluginGuard.Report report = PluginGuard.evaluate(valid()
                .rendersUi(true)
                .separateRenderThread(true)
                .renderFrameBudgetMs(8L)
                .degradeWhenOverBudget(true)
                .separateProcess(true)
                .separateMessageQueue(true)
                .permission("android.permission.SYSTEM_ALERT_WINDOW")
                .confirmedPermission("android.permission.SYSTEM_ALERT_WINDOW")
                .writePath("cache/frames")
                .quotaBytes(1024L * 1024L)
                .build(), PluginGuard.HostPolicy.defaults());
        assertTrue(report.violations().toString(), report.allowed());
    }

    @Test
    public void rule1PluginCrashDoesNotTakeHostDown() {
        PluginGuard.HostPolicy policy = PluginGuard.HostPolicy.defaults();
        assertViolation(PluginGuard.evaluate(valid().separateProcess(false).build(), policy),
                PluginGuard.Rule.NO_HOST_CRASH, "isolated-process-required");
        assertViolation(PluginGuard.evaluate(valid().crashHandlerInHost(true).build(), policy),
                PluginGuard.Rule.NO_HOST_CRASH, "host-crash-handler");
        assertViolation(PluginGuard.evaluate(valid().maxRestartsPerHour(10).build(), policy),
                PluginGuard.Rule.NO_HOST_CRASH, "restart-loop-risk");
    }

    @Test
    public void rule2NoHostPortTampering() {
        PluginGuard.HostPolicy policy = PluginGuard.HostPolicy.builder().hostReservedPorts(8765).build();
        assertViolation(PluginGuard.evaluate(valid().selfBindPorts(true).build(), policy),
                PluginGuard.Rule.NO_PORT_TAMPERING, "self-bind-forbidden");
        assertViolation(PluginGuard.evaluate(valid().port(80).build(), policy),
                PluginGuard.Rule.NO_PORT_TAMPERING, "port-not-allowed");
        assertViolation(PluginGuard.evaluate(valid().port(8765).build(), policy),
                PluginGuard.Rule.NO_PORT_TAMPERING, "host-port-conflict");
        PluginGuard.Report ok = PluginGuard.evaluate(valid().port(9000).build(), policy);
        assertTrue(ok.violations().toString(), ok.allowed());
    }

    @Test
    public void rule3ApiVersionCompatibility() {
        PluginGuard.HostPolicy policy = PluginGuard.HostPolicy.defaults();
        assertViolation(PluginGuard.evaluate(valid().api(0, 1).build(), policy),
                PluginGuard.Rule.API_COMPATIBLE, "api-too-old");
        assertViolation(PluginGuard.evaluate(valid().api(99, 1).build(), policy),
                PluginGuard.Rule.API_COMPATIBLE, "api-too-new");
        assertViolation(PluginGuard.evaluate(valid().api(2, 5).build(), policy),
                PluginGuard.Rule.API_COMPATIBLE, "host-too-old");
        PluginGuard.Report ok = PluginGuard.evaluate(valid().api(2, 2).build(), policy);
        assertTrue(ok.violations().toString(), ok.allowed());
    }

    @Test
    public void rule4NoPoisoningUnsignedUnverifiedOrForeignSource() {
        PluginGuard.HostPolicy policy = PluginGuard.HostPolicy.defaults();
        assertViolation(PluginGuard.evaluate(valid().signed(false, false).build(), policy),
                PluginGuard.Rule.NO_POISONING, "unsigned");
        assertViolation(PluginGuard.evaluate(valid().signed(true, false).build(), policy),
                PluginGuard.Rule.NO_POISONING, "bad-signature");
        assertViolation(PluginGuard.evaluate(valid().source("sideload").build(), policy),
                PluginGuard.Rule.NO_POISONING, "source-not-whitelisted");
        assertViolation(PluginGuard.evaluate(valid().scanClean(false).build(), policy),
                PluginGuard.Rule.NO_POISONING, "preinstall-scan-failed");
    }

    @Test
    public void rule5MultiplePluginsDoNotStallEachOther() {
        PluginGuard.HostPolicy policy = PluginGuard.HostPolicy.defaults();
        assertViolation(PluginGuard.evaluate(valid().separateMessageQueue(false).build(), policy),
                PluginGuard.Rule.NO_CONCURRENCY_STALL, "shared-message-queue");
        assertViolation(PluginGuard.evaluate(valid().loadTimeoutMs(5_000L).build(), policy),
                PluginGuard.Rule.NO_CONCURRENCY_STALL, "load-timeout-invalid");
        assertViolation(PluginGuard.evaluate(valid().loadTimeoutMs(0L).build(), policy),
                PluginGuard.Rule.NO_CONCURRENCY_STALL, "load-timeout-invalid");
        PluginGuard.Report ok = PluginGuard.evaluate(valid().loadTimeoutMs(500L).build(), policy);
        assertTrue(ok.violations().toString(), ok.allowed());
    }

    @Test
    public void rule6NoSystemDamagePermissionsAndQuota() {
        PluginGuard.HostPolicy policy = PluginGuard.HostPolicy.defaults();
        assertViolation(PluginGuard.evaluate(valid()
                        .permission("android.permission.WRITE_SECURE_SETTINGS").build(), policy),
                PluginGuard.Rule.NO_SYSTEM_DAMAGE, "forbidden-permission");
        assertViolation(PluginGuard.evaluate(valid()
                        .permission("android.permission.SYSTEM_ALERT_WINDOW").build(), policy),
                PluginGuard.Rule.NO_SYSTEM_DAMAGE, "unconfirmed-dangerous-permission");
        assertViolation(PluginGuard.evaluate(valid().quotaBytes(1024L * 1024L * 1024L).build(), policy),
                PluginGuard.Rule.NO_SYSTEM_DAMAGE, "quota-exceeded");

        PluginGuard.Report confirmed = PluginGuard.evaluate(valid()
                .permission("android.permission.SYSTEM_ALERT_WINDOW")
                .confirmedPermission("android.permission.SYSTEM_ALERT_WINDOW")
                .quotaBytes(1024L * 1024L)
                .build(), policy);
        assertTrue(confirmed.violations().toString(), confirmed.allowed());
    }

    @Test
    public void rule7PluginUiDoesNotStallRendering() {
        PluginGuard.HostPolicy policy = PluginGuard.HostPolicy.defaults();
        assertViolation(PluginGuard.evaluate(valid().rendersUi(true)
                        .renderFrameBudgetMs(8L).separateRenderThread(false).build(), policy),
                PluginGuard.Rule.NO_RENDER_STALL, "render-on-main-thread");
        assertViolation(PluginGuard.evaluate(valid().rendersUi(true)
                        .renderFrameBudgetMs(100L).build(), policy),
                PluginGuard.Rule.NO_RENDER_STALL, "frame-budget-invalid");
        assertViolation(PluginGuard.evaluate(valid().rendersUi(true)
                        .renderFrameBudgetMs(8L).degradeWhenOverBudget(false).build(), policy),
                PluginGuard.Rule.NO_RENDER_STALL, "no-render-degrade");
        PluginGuard.Report notUi = PluginGuard.evaluate(valid().rendersUi(false)
                .separateRenderThread(false).build(), policy);
        assertTrue(notUi.violations().toString(), notUi.allowed());
    }

    @Test
    public void rule8PluginDoesNotBlockBoot() {
        PluginGuard.HostPolicy policy = PluginGuard.HostPolicy.builder()
                .pluginDependencies("com.example.other", "com.example.hello")
                .build();
        assertViolation(PluginGuard.evaluate(valid().loadOnMainThread(true).build(), policy),
                PluginGuard.Rule.NO_BOOT_BLOCKING, "loads-on-main-thread");
        assertViolation(PluginGuard.evaluate(valid().blockingCritical(true).build(), policy),
                PluginGuard.Rule.NO_BOOT_BLOCKING, "blocking-critical-task");
        assertViolation(PluginGuard.evaluate(valid().dependencies("com.example.other").build(), policy),
                PluginGuard.Rule.NO_BOOT_BLOCKING, "dependency-cycle");
        PluginGuard.Report acyclic = PluginGuard.evaluate(valid().build(),
                PluginGuard.HostPolicy.builder()
                        .pluginDependencies("com.example.other", "com.example.hello")
                        .pluginDependencies("com.example.hello", "com.example.base")
                        .build());
        assertTrue(acyclic.violations().toString(), acyclic.allowed());
    }

    @Test
    public void rule9PluginWritesStayInItsOwnSandbox() {
        PluginGuard.HostPolicy policy = PluginGuard.HostPolicy.defaults();
        assertViolation(PluginGuard.evaluate(
                        PluginGuard.PluginDescriptor.builder("../evil").build(), policy),
                PluginGuard.Rule.NO_SANDBOX_POLLUTION, "invalid-plugin-id");
        assertViolation(PluginGuard.evaluate(valid().writePath("/data/user/0/com.dshblack.app/files/games/overlays/game1/x")
                        .build(), policy),
                PluginGuard.Rule.NO_SANDBOX_POLLUTION, "write-outside-assigned-dir");
        assertViolation(PluginGuard.evaluate(valid().writePath("../../games/overlays/game1").build(), policy),
                PluginGuard.Rule.NO_SANDBOX_POLLUTION, "write-outside-assigned-dir");
        assertViolation(PluginGuard.evaluate(valid().writePath("../other-plugin/data").build(), policy),
                PluginGuard.Rule.NO_SANDBOX_POLLUTION, "write-outside-assigned-dir");
        assertViolation(PluginGuard.evaluate(valid().writePath("  ").build(), policy),
                PluginGuard.Rule.NO_SANDBOX_POLLUTION, "empty-write-path");

        PluginGuard.PluginDescriptor.Builder absoluteOk = valid().writePath(
                "/data/user/0/com.dshblack.app/files/plugins/com.example.hello/cache");
        PluginGuard.Report ok = PluginGuard.evaluate(absoluteOk.build(), policy);
        assertTrue(ok.violations().toString(), ok.allowed());

        PluginGuard.Report viaRelative = PluginGuard.evaluate(valid().writePath("cache/data").build(), policy);
        assertTrue(viaRelative.violations().toString(), viaRelative.allowed());
    }

    @Test
    public void violationsAreAggregatedAcrossRules() {
        PluginGuard.Report report = PluginGuard.evaluate(valid()
                .separateProcess(false)
                .signed(false, false)
                .loadOnMainThread(true)
                .build(), PluginGuard.HostPolicy.defaults());
        assertFalse(report.allowed());
        Set<PluginGuard.Rule> failed = new java.util.HashSet<>();
        for (PluginGuard.Violation v : report.violations()) {
            failed.add(v.rule());
        }
        assertTrue(failed.contains(PluginGuard.Rule.NO_HOST_CRASH));
        assertTrue(failed.contains(PluginGuard.Rule.NO_POISONING));
        assertTrue(failed.contains(PluginGuard.Rule.NO_BOOT_BLOCKING));
        assertEquals(3, failed.size());
        assertEquals(3, report.violations().size());
    }
}
