package com.voiceharness.alarms;

import android.app.Activity;
import android.content.Intent;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.view.Gravity;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.TextView;

public final class RingActivity extends Activity {
    private final Handler handler = new Handler(Looper.getMainLooper());
    private TextView title;
    private final Runnable render = new Runnable() {
        @Override public void run() {
            String ringing = RingService.ringing;
            if (ringing == null) {
                finish();
                return;
            }
            title.setText(ringing);
            handler.postDelayed(this, 500);
        }
    };

    @Override public void onCreate(Bundle state) {
        super.onCreate(state);
        LinearLayout layout = new LinearLayout(this);
        layout.setOrientation(LinearLayout.VERTICAL);
        layout.setGravity(Gravity.CENTER);
        int inset = Math.round(24 * getResources().getDisplayMetrics().density);
        layout.setPadding(inset, inset, inset, inset);
        title = new TextView(this);
        title.setTextSize(34);
        title.setGravity(Gravity.CENTER);
        layout.addView(title);
        Button dismiss = new Button(this);
        dismiss.setText(R.string.dismiss_alarm);
        dismiss.setOnClickListener(view -> {
            stopService(new Intent(this, RingService.class));
            finish();
        });
        layout.addView(dismiss);
        setContentView(layout);
    }

    @Override protected void onStart() {
        super.onStart();
        render.run();
    }

    @Override protected void onStop() {
        handler.removeCallbacks(render);
        super.onStop();
    }
}
