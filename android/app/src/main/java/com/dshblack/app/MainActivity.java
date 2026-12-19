package com.dshblack.app;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.Intent;
import android.graphics.Color;
import android.os.Bundle;
import android.view.View;
import android.view.ViewGroup;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;
import android.widget.Toast;

import com.dshblack.core.safemode.SafeModeManager;

import java.io.File;

/**
 * Single-Activity entry screen built programmatically with plain android.* widgets.
 *
 * <p>Integrates {@link SafeModeManager}: every process start records a boot attempt; if the
 * previous boot never reached a first frame (crash loop / startup timeout) or safe mode is
 * already active, a dialog + button lead to {@link SafeModeActivity}.</p>
 */
public class MainActivity extends Activity {

    /** State file name under {@code filesDir}; shared with {@link SafeModeActivity}. */
    public static final String SAFE_MODE_STATE_FILE = "safe_mode.state";

    private static final String[] ENTRIES = {"对话", "模型", "插件", "搜索", "备份", "设置", "游戏区"};

    private SafeModeManager safeModeManager;
    private SafeModeManager.StartupDecision startupDecision;
    private TextView statusView;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        safeModeManager = new SafeModeManager(new File(getFilesDir(), SAFE_MODE_STATE_FILE).toPath());
        startupDecision = safeModeManager.onProcessStart();

        ScrollView scroll = new ScrollView(this);
        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        int pad = dp(16);
        root.setPadding(pad, pad, pad, pad);
        scroll.addView(root, new ViewGroup.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        TextView title = new TextView(this);
        title.setText("DSH black");
        title.setTextSize(28f);
        title.setTextColor(Color.BLACK);
        root.addView(title);

        TextView subtitle = new TextView(this);
        subtitle.setText("Android 底座 v0.1.0 · S10");
        subtitle.setTextSize(14f);
        subtitle.setTextColor(Color.DKGRAY);
        root.addView(subtitle);

        statusView = new TextView(this);
        statusView.setTextSize(14f);
        statusView.setPadding(0, dp(12), 0, dp(12));
        root.addView(statusView);

        if (startupDecision.enterSafeMode()) {
            Button safeModeButton = new Button(this);
            safeModeButton.setText("进入安全模式");
            safeModeButton.setAllCaps(false);
            safeModeButton.setOnClickListener(new View.OnClickListener() {
                @Override
                public void onClick(View v) {
                    openSafeMode();
                }
            });
            root.addView(safeModeButton, new LinearLayout.LayoutParams(
                    ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));
        }

        for (final String entry : ENTRIES) {
            Button button = new Button(this);
            button.setText(entry);
            button.setAllCaps(false);
            button.setOnClickListener(new View.OnClickListener() {
                @Override
                public void onClick(View v) {
                    onEntryClick(entry);
                }
            });
            root.addView(button, new LinearLayout.LayoutParams(
                    ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));
        }

        setContentView(scroll);
        refreshStatus();

        // The first frame is on screen: mark the boot healthy and clear the crash counter.
        scroll.post(new Runnable() {
            @Override
            public void run() {
                safeModeManager.markHealthy();
                refreshStatus();
            }
        });

        if (startupDecision.enterSafeMode()) {
            showSafeModeDialog();
        }
    }

    @Override
    protected void onResume() {
        super.onResume();
        if (statusView != null) {
            refreshStatus();
        }
    }

    private void onEntryClick(String entry) {
        if ("游戏区".equals(entry)) {
            startActivity(new Intent(this, GameAreaActivity.class));
            return;
        }
        Toast.makeText(this, "「" + entry + "」将在后续切片接入", Toast.LENGTH_SHORT).show();
    }

    private void openSafeMode() {
        startActivity(new Intent(this, SafeModeActivity.class));
    }

    private void showSafeModeDialog() {
        if (isFinishing()) {
            return;
        }
        String message;
        if (startupDecision.recoveryShell()) {
            message = "上一次在安全模式下仍异常退出，已切换到恢复壳流程。\n建议先进入安全模式查看原因并执行修复。";
        } else if (startupDecision.previousBootCrashed()) {
            message = "上一次启动未完成（连续异常 " + startupDecision.crashCount() + " 次）。\n已自动进入安全模式：插件、GPU 加速与常规渲染均被禁用。";
        } else {
            message = "安全模式处于开启状态（原因：" + startupDecision.reason() + "）。\n插件、GPU 加速与常规渲染均被禁用。";
        }
        new AlertDialog.Builder(this)
                .setTitle("安全模式")
                .setMessage(message)
                .setPositiveButton("进入安全模式", (dialog, which) -> openSafeMode())
                .setNegativeButton("稍后", null)
                .show();
    }

    private void refreshStatus() {
        StringBuilder sb = new StringBuilder();
        if (safeModeManager.isInSafeMode()) {
            sb.append("状态：安全模式（插件已禁用，GPU 加速关闭，极简渲染）");
        } else if (startupDecision.previousBootCrashed()) {
            sb.append("状态：正常（上次启动异常，连续异常 ").append(startupDecision.crashCount()).append(" 次）");
        } else if (startupDecision.stateCorrupt()) {
            sb.append("状态：正常（安全模式状态文件损坏，已重置）");
        } else {
            sb.append("状态：正常");
        }
        sb.append("\n最近启动判定：").append(startupDecision.reason());
        if (startupDecision.recoveryShell()) {
            sb.append("（建议恢复壳）");
        }
        statusView.setText(sb.toString());
    }

    private int dp(int value) {
        return (int) (getResources().getDisplayMetrics().density * value + 0.5f);
    }
}
