package com.dshblack.app;

import android.app.Activity;
import android.graphics.Color;
import android.os.Bundle;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;
import android.widget.Toast;

import com.dshblack.core.sandbox.SandboxLayout;

import java.io.File;
import java.io.IOException;
import java.util.List;

/**
 * Game area placeholder screen (S10): shows the sandbox layout state created by
 * {@link SandboxLayout} and a bottom navigation placeholder. Actual game launching arrives in a
 * later slice.
 */
public class GameAreaActivity extends Activity {

    private static final String[] NAV_ITEMS = {"首页", "游戏区", "备份", "设置"};

    private TextView sandboxInfo;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);

        LinearLayout column = new LinearLayout(this);
        column.setOrientation(LinearLayout.VERTICAL);

        TextView title = new TextView(this);
        title.setText("游戏区");
        title.setTextSize(24f);
        title.setTextColor(Color.BLACK);
        int pad = dp(16);
        title.setPadding(pad, pad, pad, dp(8));
        column.addView(title);

        ScrollView scroll = new ScrollView(this);
        LinearLayout content = new LinearLayout(this);
        content.setOrientation(LinearLayout.VERTICAL);
        content.setPadding(pad, 0, pad, pad);

        TextView desc = new TextView(this);
        desc.setText("每个游戏拥有独立可写层 / prefix / 缓存，基础层与共享池只读。"
                + "游戏列表与启动能力将在后续切片接入。");
        desc.setTextSize(14f);
        desc.setTextColor(Color.DKGRAY);
        content.addView(desc);

        sandboxInfo = new TextView(this);
        sandboxInfo.setTextSize(13f);
        sandboxInfo.setPadding(0, dp(12), 0, dp(12));
        content.addView(sandboxInfo);

        scroll.addView(content, new ViewGroup.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));
        column.addView(scroll, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f));

        // Bottom navigation placeholder.
        View divider = new View(this);
        divider.setBackgroundColor(Color.LTGRAY);
        column.addView(divider, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 1));

        LinearLayout bottomNav = new LinearLayout(this);
        bottomNav.setOrientation(LinearLayout.HORIZONTAL);
        bottomNav.setGravity(Gravity.CENTER);
        for (final String item : NAV_ITEMS) {
            Button navButton = new Button(this);
            navButton.setText(item);
            navButton.setAllCaps(false);
            navButton.setTextSize(12f);
            if ("游戏区".equals(item)) {
                navButton.setTextColor(Color.BLACK);
            } else {
                navButton.setTextColor(Color.GRAY);
            }
            navButton.setOnClickListener(new View.OnClickListener() {
                @Override
                public void onClick(View v) {
                    if ("首页".equals(item)) {
                        finish();
                    } else if ("游戏区".equals(item)) {
                        Toast.makeText(GameAreaActivity.this, "当前已在游戏区", Toast.LENGTH_SHORT).show();
                    } else {
                        Toast.makeText(GameAreaActivity.this, "「" + item + "」将在后续切片接入", Toast.LENGTH_SHORT).show();
                    }
                }
            });
            bottomNav.addView(navButton, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
        }
        column.addView(bottomNav, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        setContentView(column);
        refreshSandboxInfo();
    }

    private void refreshSandboxInfo() {
        try {
            SandboxLayout layout = SandboxLayout.create(new File(getFilesDir(), "sandbox").toPath());
            List<String> games = layout.listGames();
            StringBuilder sb = new StringBuilder();
            sb.append("沙箱根目录：").append(layout.dataDir()).append('\n');
            sb.append("只读基础层：").append(layout.baseDir()).append('\n');
            sb.append("共享只读池：").append(layout.poolDir()).append('\n');
            sb.append("已登记游戏：").append(games.isEmpty() ? "（无）" : games.toString()).append('\n');
            sb.append("安全模式：").append(isSafeModeActive() ? "开启（游戏沙箱只读）" : "关闭");
            sandboxInfo.setText(sb.toString());
        } catch (IOException | RuntimeException e) {
            sandboxInfo.setText("沙箱布局初始化失败：" + e.getClass().getSimpleName());
        }
    }

    private boolean isSafeModeActive() {
        try {
            java.nio.file.Path state = new File(getFilesDir(), MainActivity.SAFE_MODE_STATE_FILE).toPath();
            return new com.dshblack.core.safemode.SafeModeManager(state).isInSafeMode();
        } catch (RuntimeException e) {
            return false;
        }
    }

    private int dp(int value) {
        return (int) (getResources().getDisplayMetrics().density * value + 0.5f);
    }
}
