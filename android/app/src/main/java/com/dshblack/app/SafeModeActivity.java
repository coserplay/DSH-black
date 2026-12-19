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

import com.dshblack.core.repair.RepairFabric;
import com.dshblack.core.safemode.SafeModeManager;

import java.io.File;

/**
 * Safe mode screen (S10 / A12): shown when {@link SafeModeManager} decided the app must start
 * in safe mode. Safe mode disables plugins, GPU acceleration and regular rendering. The screen
 * lets the user run a repair placeholder and explicitly exit safe mode (which clears the
 * persisted safe-mode state).
 */
public class SafeModeActivity extends Activity {

    private SafeModeManager safeModeManager;
    private TextView statusView;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        safeModeManager = new SafeModeManager(new File(getFilesDir(), MainActivity.SAFE_MODE_STATE_FILE).toPath());

        ScrollView scroll = new ScrollView(this);
        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        int pad = dp(16);
        root.setPadding(pad, pad, pad, pad);
        scroll.addView(root, new ViewGroup.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        TextView title = new TextView(this);
        title.setText("安全模式");
        title.setTextSize(26f);
        title.setTextColor(Color.BLACK);
        root.addView(title);

        TextView message = new TextView(this);
        message.setText("应用已进入安全模式：\n"
                + "· 插件全部禁用\n"
                + "· GPU 加速关闭\n"
                + "· 仅使用极简渲染\n\n"
                + "如果你能正常看到本页面，说明宿主本身仍可运行。"
                + "可先尝试修复，或确认问题后退出安全模式。");
        message.setTextSize(14f);
        message.setPadding(0, dp(12), 0, dp(12));
        root.addView(message);

        statusView = new TextView(this);
        statusView.setTextSize(13f);
        statusView.setPadding(0, 0, 0, dp(12));
        root.addView(statusView);

        Button repairButton = new Button(this);
        repairButton.setText("修复（R0–R8 逐级升级）");
        repairButton.setAllCaps(false);
        repairButton.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                showRepairInfo();
            }
        });
        root.addView(repairButton, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        Button exitButton = new Button(this);
        exitButton.setText("退出安全模式");
        exitButton.setAllCaps(false);
        exitButton.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                exitSafeMode();
            }
        });
        root.addView(exitButton, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        Button backButton = new Button(this);
        backButton.setText("返回");
        backButton.setAllCaps(false);
        backButton.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                finish();
            }
        });
        root.addView(backButton, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        setContentView(scroll);
        refreshStatus();
    }

    private void refreshStatus() {
        SafeModeManager.State state = safeModeManager.readState();
        statusView.setText("安全模式状态：" + (state.isSafeMode() ? "开启" : "已关闭")
                + "\n最近原因：" + state.lastReason()
                + "\n连续异常计数：" + state.crashCount()
                + " / 阈值 " + safeModeManager.crashThreshold());
    }

    private void showRepairInfo() {
        StringBuilder sb = new StringBuilder();
        sb.append("修复等级（每级失败自动升级到下一级）：\n");
        for (RepairFabric.Level level : RepairFabric.Level.values()) {
            sb.append(level.code()).append("  ").append(level.description()).append('\n');
        }
        sb.append("\n修复工具自身崩溃时：进入 RecoveryShell → 极简静态页 → ")
                .append("数据保全覆盖重装（MinimalRestore）→ 外部导出。\n")
                .append("修复执行器将在后续切片接入，这里先展示修复链。");
        new AlertDialog.Builder(this)
                .setTitle("修复")
                .setMessage(sb.toString())
                .setPositiveButton("知道了", null)
                .show();
    }

    private void exitSafeMode() {
        safeModeManager.exitSafeMode();
        refreshStatus();
        Toast.makeText(this, "已退出安全模式", Toast.LENGTH_SHORT).show();
        Intent intent = new Intent(this, MainActivity.class);
        intent.addFlags(Intent.FLAG_ACTIVITY_CLEAR_TOP | Intent.FLAG_ACTIVITY_SINGLE_TOP);
        startActivity(intent);
        finish();
    }

    private int dp(int value) {
        return (int) (getResources().getDisplayMetrics().density * value + 0.5f);
    }
}
