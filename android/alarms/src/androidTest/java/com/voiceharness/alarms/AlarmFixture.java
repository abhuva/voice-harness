package com.voiceharness.alarms;

import android.app.Activity;
import android.app.AlarmManager;
import android.app.Instrumentation;
import android.content.Context;
import android.content.Intent;
import android.os.Bundle;
import android.os.SystemClock;
import java.util.UUID;
import org.json.JSONObject;

public final class AlarmFixture extends Instrumentation {
    @Override public void onCreate(Bundle arguments) {
        super.onCreate(arguments);
        start();
    }

    @Override public void onStart() {
        Bundle report = new Bundle();
        try {
            runFixture();
            report.putString("stream", "\nOK: set, edit, list, delete, expiry, and offline Android ringing\n");
            finish(Activity.RESULT_OK, report);
        } catch (Exception | AssertionError failure) {
            report.putString("stream", "\nFAIL: " + failure + "\n");
            finish(Activity.RESULT_CANCELED, report);
        }
    }

    private void runFixture() throws Exception {
        Context context = getTargetContext();
        DeviceAlarms alarms = new DeviceAlarms(context);
        check(alarms.snapshot().length() == 0, "Use a fresh disposable emulator installation.");
        check(alarms.permissionIssue() == null, "Grant notifications and exact alarm access first.");

        AlarmManager manager = context.getSystemService(AlarmManager.class);
        long start = System.currentTimeMillis();
        JSONObject set = apply(alarms, command("set").put("at", start + 90_000).put("label", "Fixture alarm"));
        String id = set.getJSONObject("alarm").getString("id");
        check(manager.getNextAlarmClock().getTriggerTime() == start + 90_000, "Android should register the first schedule.");

        long ringAt = System.currentTimeMillis() + 6_000;
        JSONObject edited = apply(alarms, command("edit").put("id", id).put("at", ringAt).put("label", "Edited fixture"));
        check(id.equals(edited.getJSONObject("alarm").getString("id")), "Editing must keep the original ID.");
        check(manager.getNextAlarmClock().getTriggerTime() == ringAt, "Android should register the edited schedule.");

        JSONObject second = apply(alarms, command("set").put("at", start + 120_000));
        String otherId = second.getJSONObject("alarm").getString("id");
        apply(alarms, command("delete").put("id", otherId));
        JSONObject result = apply(alarms, command("list").put("id", id));
        check(result.getJSONArray("alarms").length() == 1, "The list should exclude the deleted alarm.");
        check(manager.getNextAlarmClock().getTriggerTime() == ringAt, "Listing must never change the Android schedule.");
        JSONObject expired = alarms.apply(command("set").put("deadline", System.currentTimeMillis() - 1));
        check("expired".equals(expired.getJSONObject("result").getString("state")), "Expired requests should fail.");
        alarms.clearReceipt(expired.getString("requestId"));

        try {
            long until = SystemClock.elapsedRealtime() + 20_000;
            while (RingService.ringing == null && SystemClock.elapsedRealtime() < until) {
                SystemClock.sleep(100);
            }
            check("Edited fixture".equals(RingService.ringing), "Android should ring without the alarm screen or server.");
            check(alarms.snapshot().length() == 0, "The one-time alarm should leave the schedule after firing.");
            check(manager.getNextAlarmClock() == null, "Android should clear the old and deleted registrations.");
        } finally {
            context.stopService(new Intent(context, RingService.class));
        }
    }

    private static JSONObject command(String action) throws Exception {
        return new JSONObject().put("action", action).put("requestId", UUID.randomUUID().toString())
            .put("deadline", System.currentTimeMillis() + 30_000);
    }

    private static JSONObject apply(DeviceAlarms alarms, JSONObject command) throws Exception {
        JSONObject receipt = alarms.apply(command);
        JSONObject result = receipt.getJSONObject("result");
        check("applied".equals(result.getString("state")), result.toString());
        check(alarms.receipt().getString("requestId").equals(command.getString("requestId")), "The receipt should be durable.");
        alarms.clearReceipt(receipt.getString("requestId"));
        return result;
    }

    private static void check(boolean passed, String message) {
        if (!passed) throw new AssertionError(message);
    }
}
