package com.voiceharness.hannah;

import android.annotation.SuppressLint;
import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.ServiceInfo;
import android.media.AudioDeviceInfo;
import android.media.AudioFocusRequest;
import android.media.AudioManager;
import android.net.Uri;
import android.os.Binder;
import android.os.Handler;
import android.os.IBinder;
import android.os.Looper;
import android.os.PowerManager;
import android.os.SystemClock;

import org.json.JSONException;
import org.json.JSONObject;
import org.webrtc.PeerConnection;

import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.UUID;
import java.util.function.Consumer;

import okhttp3.Response;
import okhttp3.WebSocket;
import okhttp3.WebSocketListener;

public final class CallService extends Service {
    static final String START = "com.voiceharness.hannah.START_AUDIO";
    static final String STOP = "com.voiceharness.hannah.STOP_AUDIO";
    static final String PREFS = "hannah";
    static final String INTERRUPTED = "audio_active";
    static final String NOTICE = "audio_notice";
    private static final String REPLY_VOLUME = "reply_volume";
    private static final String CALL_SPEAKER = "call_speaker";
    private static final String SPEAKER_UNAVAILABLE = "Android could not select the phone speaker.";
    private static final String CHANNEL = "active_audio";
    private static final int NOTIFICATION = 1;
    private static final int MAX_LIVE_MESSAGES = 50;

    record State(String origin, String session, boolean active, boolean voice,
                 long elapsedStart, String stage, String issue, List<TranscriptMessage> messages) {}

    final class Connection extends Binder {
        CallService service() { return CallService.this; }
    }

    private final Handler main = new Handler(Looper.getMainLooper());
    private final Connection binder = new Connection();
    private final ArrayList<Consumer<State>> listeners = new ArrayList<>();
    private Run run;
    private State state = new State("", "", false, false, 0, "", "", List.of());

    private final class Run {
        final String key = UUID.randomUUID().toString();
        final PhoneApi api;
        final String session;
        final boolean voice;
        final LinkedHashMap<String, TranscriptMessage> messages = new LinkedHashMap<>();
        final long started = SystemClock.elapsedRealtime();
        boolean rtcWaiting;
        final Runnable connectDeadline = () -> {
            if (run == this) end(this, "Connection timed out. Check the laptop and Tailscale.", true);
        };
        final Runnable audioDeadline = () -> {
            if (run == this && rtcWaiting) end(this, "The call lost its audio connection.", true);
        };
        boolean micWaiting;
        String stage = "Connecting to the laptop…";
        String issue = "";
        WebSocket socket;
        RtcAudio rtc;
        boolean initialRequestSent;
        AudioFocusRequest focus;
        PowerManager.WakeLock wakeLock;
        int previousMode;
        boolean modeChanged;
        boolean speakerSelected;

        Run(PhoneApi api, String session, boolean voice) {
            this.api = api;
            this.session = session;
            this.voice = voice;
        }
    }

    @Override public IBinder onBind(Intent intent) { return binder; }

    void observe(Consumer<State> observer) {
        listeners.add(observer);
        observer.accept(state);
    }

    void removeObserver(Consumer<State> observer) {
        listeners.remove(observer);
    }

    void stopAudio() {
        if (run != null) end(run, run.voice ? "Call ended." : "Playback stopped.", true);
    }

    int replyVolume() {
        return ReplyVolume.limit(preferences().getInt(REPLY_VOLUME, ReplyVolume.UNITY));
    }

    void setReplyVolume(int percent) {
        int volume = ReplyVolume.limit(percent);
        preferences().edit().putInt(REPLY_VOLUME, volume).apply();
        if (run != null && run.initialRequestSent) {
            JSONObject request = PhoneApi.payload("type", "reply_volume");
            PhoneApi.put(request, "percent", volume);
            run.socket.send(request.toString());
        }
    }

    boolean speakerForCalls() {
        return preferences().getBoolean(CALL_SPEAKER, false);
    }

    boolean setSpeakerForCalls(boolean enabled) {
        if (run != null && run.modeChanged) {
            if (!selectCallSpeaker(run, getSystemService(AudioManager.class), enabled)) return false;
            if (SPEAKER_UNAVAILABLE.equals(run.issue)) {
                run.issue = "";
                publish(run);
            }
        }
        preferences().edit().putBoolean(CALL_SPEAKER, enabled).apply();
        return true;
    }

    private boolean selectCallSpeaker(Run next, AudioManager audio, boolean enabled) {
        if (!enabled) {
            if (next.speakerSelected) audio.clearCommunicationDevice();
            next.speakerSelected = false;
            return true;
        }
        for (AudioDeviceInfo device : audio.getAvailableCommunicationDevices()) {
            if (device.getType() == AudioDeviceInfo.TYPE_BUILTIN_SPEAKER
                    && audio.setCommunicationDevice(device)) {
                next.speakerSelected = true;
                return true;
            }
        }
        return false;
    }

    @Override public int onStartCommand(Intent intent, int flags, int startId) {
        if (intent != null && STOP.equals(intent.getAction())) {
            if (run != null && run.key.equals(intent.getStringExtra("audio"))) stopAudio();
            if (run == null) stopSelf();
        } else if (intent != null && START.equals(intent.getAction()) && run == null) {
            String origin = intent.getStringExtra("origin");
            String session = intent.getStringExtra("session");
            if (origin == null || session == null) {
                stopSelf();
                return START_NOT_STICKY;
            }
            try {
                start(new Run(new PhoneApi(origin), session, intent.getBooleanExtra("voice", true)));
            } catch (IllegalArgumentException | IllegalStateException | SecurityException failure) {
                if (run != null) end(run, "Android could not start audio. Open Hannah and check its permissions.", true);
                else stopSelf();
            }
        } else if (run == null) {
            stopSelf();
        }
        return START_NOT_STICKY;
    }

    @SuppressLint("WakelockTimeout") // Released at the end of the user-started audio session.
    private void start(Run next) {
        run = next;
        String title = next.voice ? "Hannah call" : "Hannah reply";
        int type = ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PLAYBACK;
        if (next.voice) {
            type |= ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE;
        }
        getSystemService(NotificationManager.class).createNotificationChannel(
                new NotificationChannel(CHANNEL, "Hannah audio", NotificationManager.IMPORTANCE_LOW));
        startForeground(NOTIFICATION, notification(next, title), type);
        preferences().edit().putBoolean(INTERRUPTED, true).remove(NOTICE).apply();
        publish(next);

        AudioManager audio = getSystemService(AudioManager.class);
        next.focus = new AudioFocusRequest.Builder(AudioManager.AUDIOFOCUS_GAIN_TRANSIENT)
                .setAudioAttributes(RtcAudio.ATTRIBUTES)
                .setWillPauseWhenDucked(true)
                .setOnAudioFocusChangeListener(change -> {
                    if (run == next && change < 0) {
                        end(next, "Android interrupted Hannah audio. Start again when audio is available.", true);
                    }
                }, main).build();
        if (audio.requestAudioFocus(next.focus) != AudioManager.AUDIOFOCUS_REQUEST_GRANTED) {
            end(next, "Android audio is in use. Try again when it becomes available.", false);
            return;
        }
        next.wakeLock = getSystemService(PowerManager.class)
                .newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "VoiceHarness:HannahAudio");
        next.wakeLock.acquire();
        main.postDelayed(next.connectDeadline, 32_000);
        next.previousMode = audio.getMode();
        audio.setMode(AudioManager.MODE_IN_COMMUNICATION);
        next.modeChanged = true;
        if (speakerForCalls() && !selectCallSpeaker(next, audio, true)) {
            next.issue = SPEAKER_UNAVAILABLE;
            publish(next);
        }
        next.rtc = new RtcAudio(this, next.voice, new RtcAudio.Listener() {
            @Override public void offer(String sdp) {
                main.post(() -> {
                    if (run == next) connect(next, sdp);
                });
            }

            @Override public void connection(PeerConnection.PeerConnectionState connection) {
                main.post(() -> connectionChanged(next, connection));
            }

            @Override public void failed(String reason) {
                fail(next, reason);
            }
        });
        next.rtc.start();
    }

    private Notification notification(Run next, String title) {
        Intent open = new Intent(this, HannahActivity.class)
                .setFlags(Intent.FLAG_ACTIVITY_CLEAR_TOP | Intent.FLAG_ACTIVITY_SINGLE_TOP);
        PendingIntent show = PendingIntent.getActivity(this, 0, open, PendingIntent.FLAG_IMMUTABLE);
        Intent stop = new Intent(this, CallService.class).setAction(STOP)
                .setData(Uri.parse("hannah://audio/" + next.key)).putExtra("audio", next.key);
        PendingIntent end = PendingIntent.getService(this, 0, stop, PendingIntent.FLAG_IMMUTABLE);
        return new Notification.Builder(this, CHANNEL)
                .setSmallIcon(R.drawable.ic_hannah)
                .setCategory(Notification.CATEGORY_SERVICE)
                .setContentTitle(title)
                .setContentText(next.voice ? "Call active" : "Playing saved reply")
                .setContentIntent(show)
                .setOnlyAlertOnce(true)
                .setOngoing(true)
                .setForegroundServiceBehavior(Notification.FOREGROUND_SERVICE_IMMEDIATE)
                .setVisibility(Notification.VISIBILITY_PUBLIC)
                .setUsesChronometer(next.voice)
                .addAction(new Notification.Action.Builder(null, next.voice ? "End call" : "Stop playback", end).build())
                .build();
    }

    private void connectionChanged(Run next, PeerConnection.PeerConnectionState connection) {
        if (run != next) return;
        switch (connection) {
            case CONNECTED -> {
                next.rtcWaiting = false;
                main.removeCallbacks(next.audioDeadline);
                publish(next);
            }
            case DISCONNECTED -> {
                next.rtcWaiting = true;
                main.removeCallbacks(next.audioDeadline);
                main.postDelayed(next.audioDeadline, 8_000);
                publish(next);
            }
            case FAILED, CLOSED -> end(next, "The call lost its audio connection. Check Tailscale and the laptop.", true);
            default -> { }
        }
    }

    private void connect(Run next, String offer) {
        JSONObject request = PhoneApi.payload("type", next.voice ? "call" : "play_reply");
        PhoneApi.put(request, "session", next.session);
        PhoneApi.put(request, "mode", "rtc");
        PhoneApi.put(request, "offer", offer);
        next.socket = next.api.openAudio(new WebSocketListener() {
            @Override public void onOpen(WebSocket socket, Response response) {
                main.post(() -> {
                    if (run != next) {
                        socket.cancel();
                        return;
                    }
                    PhoneApi.put(request, "reply_volume", replyVolume());
                    next.initialRequestSent = socket.send(request.toString());
                    if (!next.initialRequestSent) {
                        end(next, "Could not start audio on the laptop.", true);
                    }
                });
            }

            @Override public void onMessage(WebSocket socket, String text) {
                main.post(() -> receive(next, text));
            }

            @Override public void onClosing(WebSocket socket, int code, String reason) {
                socket.close(1000, null);
                disconnected(next, "Audio disconnected. Check Tailscale and the laptop.");
            }

            @Override public void onFailure(WebSocket socket, Throwable error, Response response) {
                int code = response == null ? 0 : response.code();
                disconnected(next, code == 401 || code == 403
                        ? "Access denied. Check your Tailscale login."
                        : "Audio disconnected. Check Tailscale and the laptop.");
            }
        });
    }

    private void disconnected(Run next, String message) {
        main.post(() -> {
            if (run == next) end(next, message, false);
        });
    }

    private void fail(Run next, String message) {
        main.post(() -> end(next, message, true));
    }

    private void receive(Run next, String message) {
        if (run != next) return;
        try {
            JSONObject data = new JSONObject(message);
            String text = data.optString("text");
            switch (data.optString("type")) {
                case "answer" -> next.rtc.answer(data.getString("sdp"));
                case "ready" -> main.removeCallbacks(next.connectDeadline);
                case "status" -> {
                    next.stage = text;
                    main.removeCallbacks(next.connectDeadline);
                }
                case "issue" -> next.issue = text;
                case "mic_stream" -> next.micWaiting = data.optBoolean("waiting");
                case "message" -> {
                    TranscriptMessage row = TranscriptMessage.from(data);
                    if (row.id().isEmpty()) return;
                    next.messages.put(row.id(), row);
                    if (next.messages.size() > MAX_LIVE_MESSAGES) {
                        next.messages.remove(next.messages.keySet().iterator().next());
                    }
                }
                case "ended" -> {
                    end(next, text, false);
                    return;
                }
                default -> { return; }
            }
            publish(next);
        } catch (JSONException failure) {
            end(next, "The laptop returned an invalid audio response.", true);
        }
    }

    private void publish(Run next) {
        String stage = next.rtcWaiting ? "Waiting for audio connection…" : next.micWaiting
                ? "Waiting for microphone audio…" : next.stage;
        state = new State(next.api.origin, next.session, true, next.voice,
                next.started, stage, next.issue, List.copyOf(next.messages.values()));
        dispatch();
    }

    private void dispatch() {
        for (Consumer<State> listener : List.copyOf(listeners)) listener.accept(state);
    }

    private SharedPreferences preferences() {
        return getSharedPreferences(PREFS, MODE_PRIVATE);
    }

    private void end(Run next, String message, boolean hangup) {
        if (run != next) return;
        run = null;
        main.removeCallbacks(next.connectDeadline);
        main.removeCallbacks(next.audioDeadline);
        if (next.socket != null) {
            if (hangup) next.socket.send(PhoneApi.payload("type", "hangup").toString());
            next.socket.close(1000, null);
            main.postDelayed(next.socket::cancel, 1_000);
        }
        if (next.rtc != null) next.rtc.close();
        AudioManager audio = getSystemService(AudioManager.class);
        if (next.speakerSelected) audio.clearCommunicationDevice();
        if (next.modeChanged && audio.getMode() == AudioManager.MODE_IN_COMMUNICATION) {
            audio.setMode(next.previousMode);
        }
        if (next.focus != null) audio.abandonAudioFocusRequest(next.focus);
        if (next.wakeLock != null && next.wakeLock.isHeld()) next.wakeLock.release();
        preferences().edit().putBoolean(INTERRUPTED, false)
                .putString(NOTICE, next.voice ? "Previous call ended. Open the conversation to continue."
                                               : "Previous reply playback ended.").apply();
        state = new State(next.api.origin, next.session, false, next.voice, 0,
                message, next.issue, List.copyOf(next.messages.values()));
        dispatch();
        stopForeground(STOP_FOREGROUND_REMOVE);
        stopSelf();
    }

    @Override public void onDestroy() {
        if (run != null) end(run, "Android stopped the audio session.", true);
        super.onDestroy();
    }
}
