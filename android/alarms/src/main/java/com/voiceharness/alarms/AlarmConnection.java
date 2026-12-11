package com.voiceharness.alarms;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.database.sqlite.SQLiteException;
import android.os.IBinder;
import java.io.IOException;
import java.net.URI;
import java.net.URISyntaxException;
import java.nio.charset.StandardCharsets;
import javax.net.ssl.HttpsURLConnection;
import org.json.JSONException;
import org.json.JSONObject;

public final class AlarmConnection extends Service {
    private static final String CHANNEL = "connection";
    private static final int NOTIFICATION = 1;
    private static final String PATH = "/v1/hannah-alarms-phone";
    static volatile String status = "Connection off";
    private volatile boolean closing;
    private Thread worker;

    static SharedPreferences settings(Context context) {
        return context.getSharedPreferences("alarm_connection", MODE_PRIVATE);
    }

    static String origin(String input) throws URISyntaxException {
        URI uri = new URI(input.trim());
        int port = uri.getPort();
        if (!"https".equals(uri.getScheme()) || uri.getHost() == null || !uri.getHost().endsWith(".ts.net")
                || uri.getRawUserInfo() != null || uri.getRawQuery() != null || uri.getFragment() != null
                || (!"".equals(uri.getRawPath()) && !"/".equals(uri.getRawPath()))
                || port == 0 || port > 65_535) {
            throw new URISyntaxException(input, "Use a private https://…ts.net origin");
        }
        return "https://" + uri.getHost() + (port == -1 ? "" : ":" + port);
    }

    @Override public int onStartCommand(Intent intent, int flags, int startId) {
        if (!settings(this).getBoolean("enabled", false)) {
            stopSelf();
            return START_NOT_STICKY;
        }
        if (worker == null) {
            status = "Connecting to Office PC";
            startForeground(NOTIFICATION, notification());
            String origin = settings(this).getString("origin", "");
            String token = settings(this).getString("token", "");
            worker = new Thread(() -> runConnection(origin, token), "alarm-connection");
            worker.start();
        }
        return START_STICKY;
    }

    private Notification notification() {
        NotificationManager manager = getSystemService(NotificationManager.class);
        manager.createNotificationChannel(new NotificationChannel(CHANNEL, "Office PC connection",
            NotificationManager.IMPORTANCE_LOW));
        PendingIntent open = PendingIntent.getActivity(this, 0, new Intent(this, AlarmActivity.class),
            PendingIntent.FLAG_IMMUTABLE);
        return new Notification.Builder(this, CHANNEL)
            .setSmallIcon(android.R.drawable.ic_lock_idle_alarm)
            .setContentTitle("Hannah Alarms")
            .setContentText(status)
            .setContentIntent(open)
            .setOngoing(true)
            .build();
    }

    private synchronized void report(String text) {
        if (closing || text.equals(status)) return;
        status = text;
        getSystemService(NotificationManager.class).notify(NOTIFICATION, notification());
    }

    private void runConnection(String origin, String token) {
        DeviceAlarms alarms = new DeviceAlarms(this);
        int delay = 1;
        boolean connected = false;
        while (!closing) {
            try {
                JSONObject receipt = alarms.receipt();
                if (receipt != null) {
                    post(origin, token, "/result", receipt);
                    alarms.clearReceipt(receipt.getString("requestId"));
                }
                JSONObject query = new JSONObject().put("wait", connected);
                JSONObject command = post(origin, token, "/next", query).optJSONObject("command");
                synchronized (this) {
                    if (closing) return;
                    if (command != null) alarms.apply(command);
                }
                report("Connected to Office PC");
                delay = 1;
                connected = true;
                continue;
            } catch (SQLiteException | IllegalStateException | JSONException exception) {
                report("The phone could not process a saved alarm or command");
            } catch (IOException | URISyntaxException exception) {
                report(exception instanceof RejectedCredential
                    ? "Office PC rejected the phone credential"
                    : "Waiting for Office PC over Tailscale");
            }
            connected = false;
            try {
                Thread.sleep(delay * 1_000L);
            } catch (InterruptedException stopped) {
                return;
            }
            delay = Math.min(delay * 2, 15);
        }
    }

    private JSONObject post(String origin, String token, String route, JSONObject data)
            throws IOException, URISyntaxException, JSONException {
        var target = new URI(origin + PATH + route).toURL();
        var connection = (HttpsURLConnection) target.openConnection();
        if (closing) throw new IOException("Connection is closing.");
        try {
            connection.setInstanceFollowRedirects(false);
            connection.setConnectTimeout(5_000);
            connection.setReadTimeout(27_000);
            connection.setRequestMethod("POST");
            connection.setRequestProperty("Authorization", "Bearer " + token);
            connection.setRequestProperty("Content-Type", "application/json");
            connection.setDoOutput(true);
            byte[] body = data.toString().getBytes(StandardCharsets.UTF_8);
            connection.setFixedLengthStreamingMode(body.length);
            try (var stream = connection.getOutputStream()) {
                stream.write(body);
            }
            int code = connection.getResponseCode();
            if (code == 401) throw new RejectedCredential();
            if (code != 200) throw new IOException("Office PC returned " + code);
            try (var stream = connection.getInputStream()) {
                byte[] reply = new byte[8_193];
                int size = 0;
                while (size < reply.length) {
                    int count = stream.read(reply, size, reply.length - size);
                    if (count < 0) break;
                    size += count;
                }
                if (size == reply.length) throw new IOException("Invalid response size.");
                return new JSONObject(new String(reply, 0, size, StandardCharsets.UTF_8));
            }
        } finally {
            connection.disconnect();
        }
    }

    @Override public synchronized void onDestroy() {
        closing = true;
        if (worker != null) worker.interrupt();
        // The worker closes the socket on exit or the read timeout.
        status = "Connection off";
        super.onDestroy();
    }

    @Override public IBinder onBind(Intent intent) {
        return null;
    }

    private static final class RejectedCredential extends IOException {}
}
