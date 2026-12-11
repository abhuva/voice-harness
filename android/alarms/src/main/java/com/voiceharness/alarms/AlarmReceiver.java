package com.voiceharness.alarms;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.database.sqlite.SQLiteException;
import android.util.Log;
import org.json.JSONException;

public final class AlarmReceiver extends BroadcastReceiver {
    @Override public void onReceive(Context context, Intent intent) {
        DeviceAlarms alarms = new DeviceAlarms(context);
        try {
            if (DeviceAlarms.FIRE.equals(intent.getAction())) {
                String label = alarms.consume(intent.getData());
                if (label != null) {
                    RingService.startRinging(context, label);
                }
            } else {
                alarms.restore();
            }
        } catch (SQLiteException | JSONException | IllegalStateException | SecurityException exception) {
            Log.w("HannahAlarms", "Android could not process a scheduled alarm.", exception);
        }
    }
}
