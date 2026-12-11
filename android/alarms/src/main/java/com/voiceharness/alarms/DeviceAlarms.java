package com.voiceharness.alarms;

import android.app.AlarmManager;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.content.ContentValues;
import android.content.Context;
import android.content.Intent;
import android.database.sqlite.SQLiteDatabase;
import android.database.sqlite.SQLiteOpenHelper;
import android.net.Uri;
import java.time.Instant;
import java.time.ZoneId;
import java.time.format.DateTimeFormatter;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.List;
import java.util.UUID;
import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

final class DeviceAlarms {
    static final String FIRE = "com.voiceharness.alarms.FIRE";
    private static final Object LOCK = new Object();
    private static final int LIMIT = 50;
    private static final DateTimeFormatter DATE = DateTimeFormatter.ofPattern("EEE, d MMM yyyy HH:mm z (XXX)");
    private static Store sharedStore;
    private final Context context;
    private final Store store;
    private final AlarmManager manager;

    DeviceAlarms(Context context) {
        this.context = context.getApplicationContext();
        synchronized (LOCK) {
            if (sharedStore == null) sharedStore = new Store(this.context);
            store = sharedStore;
        }
        manager = context.getSystemService(AlarmManager.class);
    }

    private JSONObject read() throws JSONException {
        try (var rows = store.getReadableDatabase().rawQuery("SELECT json FROM alarm_state WHERE id = 1", null)) {
            return new JSONObject(rows.moveToFirst() ? rows.getString(0) : "{\"alarms\":{}}");
        }
    }

    private void save(JSONObject state) {
        ContentValues row = new ContentValues();
        row.put("id", 1);
        row.put("json", state.toString());
        store.getWritableDatabase().replaceOrThrow("alarm_state", null, row);
    }

    String permissionIssue() {
        if (!manager.canScheduleExactAlarms()) return "Allow Alarms & reminders on the phone.";
        NotificationManager notifications = context.getSystemService(NotificationManager.class);
        if (!notifications.areNotificationsEnabled()) return "Allow app notifications on the phone.";
        var channel = notifications.getNotificationChannel(RingService.CHANNEL);
        if (channel != null && channel.getImportance() == NotificationManager.IMPORTANCE_NONE) {
            return "Enable the Ringing alarms notification channel on the phone.";
        }
        return null;
    }

    JSONObject receipt() throws JSONException {
        synchronized (LOCK) {
            return read().optJSONObject("receipt");
        }
    }

    void clearReceipt(String id) throws JSONException {
        synchronized (LOCK) {
            JSONObject state = read();
            JSONObject receipt = state.optJSONObject("receipt");
            if (receipt == null || !id.equals(receipt.getString("requestId"))) return;
            state.remove("receipt");
            save(state);
        }
    }

    JSONObject apply(JSONObject command) throws JSONException {
        synchronized (LOCK) {
            JSONObject state = read();
            JSONObject alarms = state.getJSONObject("alarms");
            String requestId = command.getString("requestId");
            if (state.has("receipt")) throw new IllegalStateException("The previous alarm result is pending.");
            String action = command.getString("action");
            JSONObject previous = (action.equals("edit") || action.equals("delete"))
                ? alarms.optJSONObject(command.getString("id")) : null;
            JSONObject result;
            JSONObject replacement = null;
            long now = System.currentTimeMillis();
            if (now >= command.getLong("deadline") || (command.has("at") && now >= command.getLong("at"))) {
                result = new JSONObject().put("state", "expired");
            } else if (action.equals("list")) {
                result = new JSONObject().put("state", "applied").put("alarms", snapshot(alarms));
            } else if (!action.equals("set") && previous == null) {
                result = reject("That alarm is no longer scheduled. List the phone alarms again.");
            } else if (action.equals("delete")) {
                alarms.remove(previous.getString("id"));
                result = new JSONObject().put("state", "applied");
            } else {
                result = change(command, alarms, previous, now);
                if ("applied".equals(result.getString("state"))) {
                    replacement = result.getJSONObject("alarm");
                    alarms.put(replacement.getString("id"), replacement);
                    result.put("alarm", publicRecord(replacement));
                }
            }
            JSONObject receipt = new JSONObject().put("requestId", requestId).put("result", result);
            state.put("receipt", receipt);
            boolean saved = false;
            try {
                save(state);
                saved = true;
            } finally {
                if (!saved && replacement != null) cancel(replacement);
            }
            if (previous != null && "applied".equals(result.getString("state"))) cancel(previous);
            return receipt;
        }
    }

    private JSONObject change(JSONObject command, JSONObject alarms, JSONObject previous, long now) throws JSONException {
        if (previous == null && alarms.length() >= LIMIT) return reject("The phone supports up to 50 scheduled alarms.");
        String permission = permissionIssue();
        if (permission != null) return reject(permission);
        String id = previous == null ? UUID.randomUUID().toString() : previous.getString("id");
        long at = command.optLong("at", previous == null ? 0 : previous.getLong("at"));
        if (at <= now) return reject("That alarm time has passed. Choose a future time.");
        String label = command.optString("label", previous == null ? "" : previous.getString("label"));
        JSONObject alarm = new JSONObject().put("id", id).put("at", at).put("label", label)
            .put("version", command.getString("requestId"));
        try {
            schedule(alarm);
        } catch (SecurityException exception) {
            return reject("Android refused exact alarm scheduling. Check Alarms & reminders access.");
        }
        return new JSONObject().put("state", "applied").put("alarm", alarm);
    }

    private static JSONObject reject(String message) throws JSONException {
        return new JSONObject().put("state", "rejected").put("error", message);
    }

    JSONArray snapshot() throws JSONException {
        synchronized (LOCK) {
            return snapshot(read().getJSONObject("alarms"));
        }
    }

    private static JSONArray snapshot(JSONObject alarms) throws JSONException {
        List<JSONObject> ordered = new ArrayList<>();
        var ids = alarms.keys();
        while (ids.hasNext()) ordered.add(publicRecord(alarms.getJSONObject(ids.next())));
        ordered.sort(Comparator.comparingLong(alarm -> alarm.optLong("at")));
        return new JSONArray(ordered);
    }

    private static JSONObject publicRecord(JSONObject alarm) throws JSONException {
        long at = alarm.getLong("at");
        return new JSONObject().put("id", alarm.getString("id")).put("label", alarm.getString("label")).put("at", at)
            .put("displayAt", DATE.withZone(ZoneId.systemDefault()).format(Instant.ofEpochMilli(at)));
    }

    private PendingIntent pending(JSONObject alarm, int flags) throws JSONException {
        Uri identity = Uri.parse("hannah-alarms://ring/" + alarm.getString("id") + "/" + alarm.getString("version"));
        Intent intent = new Intent(context, AlarmReceiver.class).setAction(FIRE).setData(identity);
        return PendingIntent.getBroadcast(context, 0, intent, flags | PendingIntent.FLAG_IMMUTABLE);
    }

    private void schedule(JSONObject alarm) throws JSONException {
        PendingIntent show = PendingIntent.getActivity(context, 0, new Intent(context, AlarmActivity.class),
            PendingIntent.FLAG_IMMUTABLE);
        manager.setAlarmClock(new AlarmManager.AlarmClockInfo(alarm.getLong("at"), show), pending(alarm, 0));
    }

    private void cancel(JSONObject alarm) throws JSONException {
        PendingIntent operation = pending(alarm, PendingIntent.FLAG_NO_CREATE);
        if (operation != null) {
            manager.cancel(operation);
            operation.cancel();
        }
    }

    String consume(Uri identity) throws JSONException {
        synchronized (LOCK) {
            if (identity == null || identity.getPathSegments().size() != 2) return null;
            String id = identity.getPathSegments().get(0);
            String version = identity.getPathSegments().get(1);
            JSONObject state = read();
            JSONObject alarms = state.getJSONObject("alarms");
            JSONObject alarm = alarms.optJSONObject(id);
            if (alarm == null || !version.equals(alarm.getString("version"))) return null;
            alarms.remove(id);
            save(state);
            return alarm.getString("label");
        }
    }

    void restore() throws JSONException {
        synchronized (LOCK) {
            JSONObject state = read();
            JSONObject alarms = state.getJSONObject("alarms");
            long now = System.currentTimeMillis();
            boolean changed = false;
            var ids = alarms.keys();
            while (ids.hasNext()) {
                JSONObject alarm = alarms.getJSONObject(ids.next());
                if (alarm.getLong("at") <= now) {
                    cancel(alarm);
                    ids.remove();
                    changed = true;
                } else if (manager.canScheduleExactAlarms()) {
                    schedule(alarm);
                }
            }
            if (changed) save(state);
        }
    }

    private static final class Store extends SQLiteOpenHelper {
        Store(Context context) {
            super(context, "hannah_alarms.db", null, 1);
        }

        @Override public void onCreate(SQLiteDatabase db) {
            db.execSQL("CREATE TABLE alarm_state (id INTEGER PRIMARY KEY, json TEXT NOT NULL)");
        }

        @Override public void onUpgrade(SQLiteDatabase db, int oldVersion, int newVersion) {
            throw new IllegalStateException("Unknown alarm database version.");
        }
    }
}
