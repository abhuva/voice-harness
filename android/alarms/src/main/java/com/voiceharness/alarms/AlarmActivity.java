package com.voiceharness.alarms;

import android.Manifest;
import android.app.Activity;
import android.app.NotificationManager;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.database.sqlite.SQLiteException;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.provider.Settings;
import android.text.InputType;
import android.view.View;
import android.view.WindowInsets;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;
import org.json.JSONException;

public final class AlarmActivity extends Activity {
    private final Handler handler = new Handler(Looper.getMainLooper());
    private SharedPreferences settings;
    private DeviceAlarms alarms;
    private LinearLayout layout;
    private EditText origin;
    private EditText token;
    private TextView status;
    private TextView readiness;
    private TextView scheduled;
    private Button connection;
    private Button permissions;
    private String setupIssue;
    private final Runnable render = new Runnable() {
        @Override public void run() {
            update();
            handler.postDelayed(this, 1_000);
        }
    };

    @Override public void onCreate(Bundle state) {
        super.onCreate(state);
        settings = AlarmConnection.settings(this);
        alarms = new DeviceAlarms(this);

        ScrollView scroll = new ScrollView(this);
        layout = new LinearLayout(this);
        layout.setOrientation(LinearLayout.VERTICAL);
        int inset = Math.round(24 * getResources().getDisplayMetrics().density);
        layout.setPadding(inset, inset, inset, inset);
        scroll.setOnApplyWindowInsetsListener((view, insets) -> {
            var bars = insets.getInsets(WindowInsets.Type.systemBars() | WindowInsets.Type.displayCutout());
            layout.setPadding(inset + bars.left, inset + bars.top, inset + bars.right, inset + bars.bottom);
            return insets;
        });
        scroll.addView(layout);
        text("Hannah Alarms", 32).setAccessibilityHeading(true);
        status = text("", 17);
        status.setAccessibilityLiveRegion(View.ACCESSIBILITY_LIVE_REGION_POLITE);
        readiness = text("", 16);
        readiness.setAccessibilityLiveRegion(View.ACCESSIBILITY_LIVE_REGION_POLITE);
        permissions = button("Alarm permissions", this::grantPermissions);
        button("Battery optimization settings", () -> startActivity(new Intent(Settings.ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS)));
        origin = field("Private Office PC HTTPS origin", InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_URI,
            settings.getString("origin", ""));
        token = field("Phone token", InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_PASSWORD,
            settings.getString("token", ""));
        connection = button("Connect", this::toggleConnection);
        text("Scheduled alarms", 23).setAccessibilityHeading(true);
        scheduled = text("", 18);
        setContentView(scroll);
    }

    private TextView text(String value, int size) {
        TextView view = new TextView(this);
        view.setText(value);
        view.setTextSize(size);
        int gap = Math.round(12 * getResources().getDisplayMetrics().density);
        LinearLayout.LayoutParams params = new LinearLayout.LayoutParams(-1, -2);
        params.bottomMargin = gap;
        layout.addView(view, params);
        return view;
    }

    private Button button(String label, Runnable action) {
        Button button = new Button(this);
        button.setText(label);
        button.setOnClickListener(view -> action.run());
        layout.addView(button);
        return button;
    }

    private EditText field(String label, int type, String value) {
        EditText field = new EditText(this);
        field.setId(View.generateViewId());
        field.setInputType(type);
        field.setSingleLine(true);
        field.setText(value);
        text(label, 16).setLabelFor(field.getId());
        layout.addView(field);
        return field;
    }

    private void update() {
        boolean enabled = settings.getBoolean("enabled", false);
        show(status, setupIssue == null ? (enabled ? AlarmConnection.status : "Connection off") : setupIssue);
        String permission = alarms.permissionIssue();
        NotificationManager notifications = getSystemService(NotificationManager.class);
        boolean fullScreen = Build.VERSION.SDK_INT < 34 || notifications.canUseFullScreenIntent();
        if (permission == null && !fullScreen) permission = "Enable full-screen alerts for the lock-screen alarm screen.";
        show(readiness, permission == null ? "" : permission);
        readiness.setVisibility(permission == null ? View.GONE : View.VISIBLE);
        permissions.setVisibility(permission == null ? View.GONE : View.VISIBLE);
        origin.setEnabled(!enabled);
        token.setEnabled(!enabled);
        show(connection, enabled ? "Disconnect" : "Connect");
        try {
            var items = alarms.snapshot();
            StringBuilder rows = new StringBuilder();
            for (int i = 0; i < items.length(); i++) {
                var alarm = items.getJSONObject(i);
                if (i > 0) rows.append("\n\n");
                if (!alarm.getString("label").isEmpty()) rows.append(alarm.getString("label")).append('\n');
                rows.append(alarm.getString("displayAt"));
            }
            show(scheduled, rows.length() == 0 ? "No alarms scheduled" : rows.toString());
        } catch (SQLiteException | JSONException exception) {
            show(scheduled, "The phone could not read its saved alarms.");
        }
    }

    private static void show(TextView view, String text) {
        if (!text.contentEquals(view.getText())) view.setText(text);
    }

    private void toggleConnection() {
        setupIssue = null;
        Intent service = new Intent(this, AlarmConnection.class);
        if (settings.getBoolean("enabled", false)) {
            if (settings.edit().putBoolean("enabled", false).commit()) stopService(service);
            else setupIssue = "The phone could not save the connection setting.";
        } else {
            try {
                String address = AlarmConnection.origin(origin.getText().toString());
                String secret = token.getText().toString().trim();
                if (!secret.matches("[A-Za-z0-9_-]{32,128}")) {
                    setupIssue = "Enter the 32–128 character phone token.";
                } else if (settings.edit().putString("origin", address).putString("token", secret)
                        .putBoolean("enabled", true).commit()) {
                    startForegroundService(service);
                } else {
                    setupIssue = "The phone could not save the connection setting.";
                }
            } catch (java.net.URISyntaxException exception) {
                setupIssue = "Enter the private HTTPS address ending in .ts.net, including the port if required.";
            }
        }
        update();
    }

    private void grantPermissions() {
        if (Build.VERSION.SDK_INT >= 33 && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS)
                != PackageManager.PERMISSION_GRANTED && !settings.getBoolean("notificationPrompted", false)) {
            settings.edit().putBoolean("notificationPrompted", true).apply();
            requestPermissions(new String[]{Manifest.permission.POST_NOTIFICATIONS}, 1);
        } else if (!getSystemService(android.app.AlarmManager.class).canScheduleExactAlarms()) {
            startActivity(new Intent(Settings.ACTION_REQUEST_SCHEDULE_EXACT_ALARM, Uri.parse("package:" + getPackageName())));
        } else if (alarms.permissionIssue() != null) {
            startActivity(new Intent(Settings.ACTION_APP_NOTIFICATION_SETTINGS).putExtra(Settings.EXTRA_APP_PACKAGE, getPackageName()));
        } else if (Build.VERSION.SDK_INT >= 34) {
            startActivity(new Intent(Settings.ACTION_MANAGE_APP_USE_FULL_SCREEN_INTENT, Uri.parse("package:" + getPackageName())));
        }
    }

    @Override protected void onStart() {
        super.onStart();
        if (settings.getBoolean("enabled", false)) startForegroundService(new Intent(this, AlarmConnection.class));
        render.run();
    }

    @Override protected void onStop() {
        handler.removeCallbacks(render);
        super.onStop();
    }
}
