package com.voiceharness.alarms;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Context;
import android.content.Intent;
import android.media.AudioAttributes;
import android.media.Ringtone;
import android.media.RingtoneManager;
import android.os.Handler;
import android.os.IBinder;
import android.os.Looper;
import android.os.PowerManager;

public final class RingService extends Service {
    static final String CHANNEL = "ringing";
    private static final String DISMISS = "com.voiceharness.alarms.DISMISS";
    private static final String STARTUP_GENERATION = "startupGeneration";
    private static final int NOTIFICATION = 2;
    private static PowerManager.WakeLock startupLock;
    private static int startupGeneration;
    private final Handler timer = new Handler(Looper.getMainLooper());
    private Ringtone ringtone;
    static volatile String ringing;

    static void startRinging(Context context, String label) {
        // The receiver and service both run on the app's main thread.
        if (startupLock == null) {
            startupLock = context.getSystemService(PowerManager.class)
                .newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "VoiceHarness:HannahAlarmStartup");
            startupLock.setReferenceCounted(false);
        }
        boolean alreadyHeld = startupLock.isHeld();
        int generation = startupGeneration + 1;
        startupLock.acquire(15_000);
        try {
            context.startForegroundService(new Intent(context, RingService.class)
                .putExtra("label", label).putExtra(STARTUP_GENERATION, generation));
            startupGeneration = generation;
        } catch (RuntimeException exception) {
            if (!alreadyHeld && startupLock.isHeld()) startupLock.release();
            throw exception;
        }
    }

    @Override public int onStartCommand(Intent intent, int flags, int startId) {
        if (intent == null || DISMISS.equals(intent.getAction())) {
            stopSelf();
            return START_NOT_STICKY;
        }
        try {
            String label = intent.getStringExtra("label");
            String title = label == null || label.isEmpty() ? "Alarm" : label;
            startForeground(NOTIFICATION, notification(title));
            startPlayback();
            ringing = title;
            timer.removeCallbacksAndMessages(null);
            timer.postDelayed(() -> stopSelf(), 600_000);
        } finally {
            // A newer alarm may have started while this service request was pending.
            if (intent.getIntExtra(STARTUP_GENERATION, 0) == startupGeneration
                    && startupLock != null && startupLock.isHeld()) {
                startupLock.release();
            }
        }
        return START_NOT_STICKY;
    }

    private void startPlayback() {
        if (ringtone == null) {
            var uri = RingtoneManager.getActualDefaultRingtoneUri(this, RingtoneManager.TYPE_ALARM);
            if (uri == null) uri = RingtoneManager.getDefaultUri(RingtoneManager.TYPE_ALARM);
            ringtone = RingtoneManager.getRingtone(this, uri);
            if (ringtone != null) {
                ringtone.setAudioAttributes(new AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_ALARM)
                    .setContentType(AudioAttributes.CONTENT_TYPE_SONIFICATION).build());
                ringtone.setLooping(true);
                ringtone.play();
            }
        }
    }

    private Notification notification(String label) {
        NotificationManager manager = getSystemService(NotificationManager.class);
        NotificationChannel channel = new NotificationChannel(CHANNEL, "Ringing alarms", NotificationManager.IMPORTANCE_HIGH);
        channel.setSound(null, null);
        manager.createNotificationChannel(channel);
        PendingIntent open = PendingIntent.getActivity(this, 1, new Intent(this, RingActivity.class),
            PendingIntent.FLAG_IMMUTABLE);
        PendingIntent dismiss = PendingIntent.getService(this, 1, new Intent(this, RingService.class).setAction(DISMISS),
            PendingIntent.FLAG_IMMUTABLE);
        return new Notification.Builder(this, CHANNEL)
            .setSmallIcon(android.R.drawable.ic_lock_idle_alarm)
            .setCategory(Notification.CATEGORY_ALARM)
            .setContentTitle(label)
            .setContentText("Hannah Alarms")
            .setVisibility(Notification.VISIBILITY_PRIVATE)
            .setContentIntent(open)
            .setFullScreenIntent(open, true)
            .setForegroundServiceBehavior(Notification.FOREGROUND_SERVICE_IMMEDIATE)
            .addAction(new Notification.Action.Builder(null, getString(R.string.dismiss_alarm), dismiss).build())
            .setOngoing(true)
            .build();
    }

    @Override public void onDestroy() {
        timer.removeCallbacksAndMessages(null);
        if (ringtone != null) ringtone.stop();
        ringing = null;
        super.onDestroy();
    }

    @Override public IBinder onBind(Intent intent) {
        return null;
    }
}
