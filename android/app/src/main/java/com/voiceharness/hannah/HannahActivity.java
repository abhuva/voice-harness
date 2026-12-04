package com.voiceharness.hannah;

import android.Manifest;
import android.app.Activity;
import android.app.AlertDialog;
import android.content.ComponentName;
import android.content.Intent;
import android.content.ServiceConnection;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.graphics.Color;
import android.graphics.Insets;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.media.AudioManager;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.IBinder;
import android.os.Looper;
import android.text.InputType;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.view.WindowInsets;
import android.view.inputmethod.InputMethodManager;
import android.widget.BaseAdapter;
import android.widget.Button;
import android.widget.Chronometer;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.ListView;
import android.widget.SeekBar;
import android.widget.Switch;
import android.widget.TextView;

import org.json.JSONArray;
import org.json.JSONObject;

import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.function.Consumer;

import okhttp3.Call;

public final class HannahActivity extends Activity {
    private static final int PAPER = Color.rgb(16, 26, 28);
    private static final int INK = Color.rgb(235, 244, 241);
    private static final int MUTED = Color.rgb(173, 194, 187);
    private static final int ACCENT = Color.rgb(165, 223, 206);
    private static final int INCOMING = Color.rgb(33, 49, 51);
    private static final int OUTGOING = Color.rgb(31, 65, 60);
    private static final int PERMISSIONS = 1;
    private static final String ORIGIN = "origin";
    private static final String SESSION = "session";
    private static final String TITLE = "title";

    private final Handler main = new Handler(Looper.getMainLooper());
    private final Runnable refresh = this::refreshConversation;
    private final Consumer<CallService.State> observer = this::audioChanged;
    private final ServiceConnection connection = new ServiceConnection() {
        @Override public void onServiceConnected(ComponentName name, IBinder binder) {
            service = ((CallService.Connection) binder).service();
            startingAudio = false;
            service.observe(observer);
            render();
        }

        @Override public void onServiceDisconnected(ComponentName name) {
            if (service != null) service.removeObserver(observer);
            service = null;
            startingAudio = false;
            audio = null;
            feedback("Android interrupted the audio service. Check the conversation.");
            reload();
        }
    };

    private SharedPreferences preferences;
    private PhoneSubmission submissions;
    private PhoneApi api;
    private String session = "";
    private String title = "";
    private JSONObject view;
    private JSONObject olderPage;
    private String noticeText = "";
    private String loadFailure = "";
    private Call pageRequest;
    private Call historyRequest;
    private Call sessionsRequest;
    private Call receiptRequest;
    private boolean started;
    private boolean bound;
    private boolean pendingCommand;
    private boolean startingAudio;
    private boolean requestedVoice;
    private CallService service;
    private CallService.State audio;

    private TextView profile;
    private TextView stage;
    private TextView notice;
    private Chronometer clock;
    private ListView transcript;
    private TranscriptAdapter adapter;
    private EditText composer;
    private Button host;
    private Button sessions;
    private Button older;
    private Button latest;
    private Button send;
    private Button discardPending;
    private Button call;
    private Button stop;
    private Button replay;
    private Button audioControls;

    @Override public void onCreate(Bundle saved) {
        super.onCreate(saved);
        preferences = getSharedPreferences(CallService.PREFS, MODE_PRIVATE);
        submissions = new PhoneSubmission(preferences);
        String origin = preferences.getString(ORIGIN, "");
        if (!origin.isEmpty()) api = new PhoneApi(origin);
        session = preferences.getString(SESSION, "");
        title = preferences.getString(TITLE, "");
        if (preferences.getBoolean(CallService.INTERRUPTED, false)) {
            noticeText = "If the previous call ended unexpectedly, check the conversation before starting again.";
        } else {
            noticeText = preferences.getString(CallService.NOTICE, "");
        }
        PhoneSubmission.Pending pending = submissions.pending();
        if (pending != null) {
            api = new PhoneApi(pending.origin());
            session = pending.session();
            noticeText = "Checking the previous send with the laptop…";
        } else if (submissions.legacyPending()) {
            noticeText = "Previous send status unknown. Check the conversation before sending again.";
        }
        buildScreen();
        if (saved != null) {
            composer.setText(saved.getString("draft", ""));
            requestedVoice = saved.getBoolean("requested_voice");
        }
        if (pending != null) composer.setText(pending.text());
        render();
    }

    @Override public void onSaveInstanceState(Bundle out) {
        super.onSaveInstanceState(out);
        out.putString("draft", composer.getText().toString());
        out.putBoolean("requested_voice", requestedVoice);
    }

    @Override public void onStart() {
        super.onStart();
        started = true;
        bound = bindService(new Intent(this, CallService.class), connection, BIND_AUTO_CREATE);
        if (api == null) feedback("Enter the private phone link from Monitor.");
        else if (session.isEmpty()) loadSessions(false);
        else refreshConversation();
    }

    @Override public void onStop() {
        started = false;
        main.removeCallbacks(refresh);
        cancelReads();
        if (service != null) service.removeObserver(observer);
        if (bound) unbindService(connection);
        service = null;
        bound = false;
        clock.stop();
        super.onStop();
    }

    private void buildScreen() {
        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setBackgroundColor(PAPER);
        root.setOnApplyWindowInsetsListener((content, window) -> {
            Insets sys = window.getInsets(WindowInsets.Type.systemBars() | WindowInsets.Type.displayCutout());
            Insets ime = window.getInsets(WindowInsets.Type.ime());
            content.setPadding(dp(16) + sys.left, dp(10) + sys.top, dp(16) + sys.right,
                    dp(12) + Math.max(sys.bottom, ime.bottom));
            return window;
        });
        setContentView(root);

        LinearLayout header = row(root, Gravity.CENTER_VERTICAL);
        TextView heading = text("Kindroid Hannah", 25, INK);
        heading.setTypeface(Typeface.DEFAULT, Typeface.BOLD);
        heading.setAccessibilityHeading(true);
        header.addView(heading, new LinearLayout.LayoutParams(0, -2, 1));
        host = button("Host", this::editHost);
        host.setContentDescription("Change host");
        header.addView(host);

        sessions = button("Choose conversation", () -> loadSessions(true));
        root.addView(sessions, new LinearLayout.LayoutParams(-1, -2));
        profile = text("", 13, MUTED);
        root.addView(profile);

        LinearLayout paging = row(root, Gravity.CENTER_VERTICAL);
        older = addAction(paging, "Older", this::loadOlder);
        older.setContentDescription("Older messages");
        latest = addAction(paging, "Latest", this::showLatest);
        latest.setContentDescription("Latest messages");

        transcript = new ListView(this);
        transcript.setContentDescription("Conversation transcript");
        transcript.setDivider(null);
        transcript.setSelector(android.R.color.transparent);
        adapter = new TranscriptAdapter();
        transcript.setAdapter(adapter);
        root.addView(transcript, new LinearLayout.LayoutParams(-1, 0, 1));

        LinearLayout status = row(root, Gravity.CENTER_VERTICAL);
        clock = new Chronometer(this);
        clock.setTextColor(ACCENT);
        clock.setPadding(0, 0, dp(8), 0);
        clock.setContentDescription("Call duration");
        status.addView(clock);
        stage = text("", 14, ACCENT);
        stage.setAccessibilityLiveRegion(View.ACCESSIBILITY_LIVE_REGION_POLITE);
        status.addView(stage, new LinearLayout.LayoutParams(0, -2, 1));
        audioControls = button("Audio", this::editAudio);
        status.addView(audioControls);
        notice = text("", 14, INK);
        notice.setAccessibilityLiveRegion(View.ACCESSIBILITY_LIVE_REGION_POLITE);
        root.addView(notice);
        discardPending = button("Resolve pending send", this::resolvePendingSend);
        root.addView(discardPending);

        LinearLayout compose = row(root, Gravity.BOTTOM);
        composer = new EditText(this);
        composer.setSaveEnabled(false);
        composer.setTextColor(INK);
        composer.setHintTextColor(MUTED);
        composer.setHint("Type a message");
        composer.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_FLAG_CAP_SENTENCES
                | InputType.TYPE_TEXT_FLAG_MULTI_LINE);
        composer.setMaxLines(4);
        composer.setMinHeight(dp(48));
        compose.addView(composer, new LinearLayout.LayoutParams(0, -2, 1));
        send = button("Send", this::sendText);
        compose.addView(send);

        LinearLayout controls = row(root, Gravity.CENTER_VERTICAL);
        call = addAction(controls, "Call", () -> requestAudio(true));
        replay = addAction(controls, "Play last reply", () -> requestAudio(false));
        stop = addAction(controls, "Stop", this::stopWork);
    }

    private LinearLayout row(LinearLayout parent, int gravity) {
        LinearLayout row = new LinearLayout(this);
        row.setGravity(gravity);
        parent.addView(row, new LinearLayout.LayoutParams(-1, -2));
        return row;
    }

    private Button addAction(LinearLayout row, String label, Runnable action) {
        Button button = button(label, action);
        LinearLayout.LayoutParams space = new LinearLayout.LayoutParams(0, -2, 1);
        space.setMargins(dp(2), 0, dp(2), 0);
        row.addView(button, space);
        return button;
    }

    private Button button(String label, Runnable action) {
        Button button = new Button(this);
        button.setAllCaps(false);
        button.setMinHeight(dp(48));
        button.setText(label);
        button.setOnClickListener(clicked -> action.run());
        return button;
    }

    private TextView text(String value, int size, int color) {
        TextView text = new TextView(this);
        text.setText(value);
        text.setTextSize(size);
        text.setTextColor(color);
        return text;
    }

    private int dp(int size) {
        return Math.round(size * getResources().getDisplayMetrics().density);
    }

    private void editAudio() {
        if (service == null) return;
        LinearLayout controls = new LinearLayout(this);
        controls.setOrientation(LinearLayout.VERTICAL);
        controls.setPadding(dp(24), dp(12), dp(24), 0);

        int initialVolume = service.replyVolume();
        TextView label = text("Reply volume · " + initialVolume + "%", 16, INK);
        controls.addView(label);
        SeekBar volume = new SeekBar(this);
        volume.setContentDescription("Reply volume");
        volume.setMax(ReplyVolume.MAX);
        volume.setKeyProgressIncrement(10);
        volume.setProgress(initialVolume);
        volume.setMinimumHeight(dp(48));
        volume.setOnSeekBarChangeListener(new SeekBar.OnSeekBarChangeListener() {
            @Override public void onProgressChanged(SeekBar bar, int percent, boolean fromUser) {
                setText(label, "Reply volume · " + percent + "%");
                if (fromUser && service != null) service.setReplyVolume(percent);
            }

            @Override public void onStartTrackingTouch(SeekBar bar) {}
            @Override public void onStopTrackingTouch(SeekBar bar) {}
        });
        controls.addView(volume, new LinearLayout.LayoutParams(-1, dp(48)));

        Switch speaker = new Switch(this);
        speaker.setText("Use phone speaker");
        speaker.setMinHeight(dp(48));
        speaker.setChecked(service.speakerForCalls());
        controls.addView(speaker);
        TextView routeStatus = text("", 14, MUTED);
        routeStatus.setAccessibilityLiveRegion(View.ACCESSIBILITY_LIVE_REGION_POLITE);
        controls.addView(routeStatus);
        speaker.setOnCheckedChangeListener((button, enabled) -> {
            if (service == null || enabled == service.speakerForCalls()) return;
            if (service.setSpeakerForCalls(enabled)) {
                setText(routeStatus, "");
            } else {
                speaker.setChecked(!enabled);
                setText(routeStatus, "Android could not select the phone speaker.");
            }
        });
        new AlertDialog.Builder(this).setTitle("Audio").setView(controls).setPositiveButton("Done", null).show();
    }

    private void editHost() {
        EditText address = new EditText(this);
        address.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_URI);
        address.setSingleLine(true);
        address.setText(api == null ? "https://" : api.origin);
        address.setSelection(address.length());
        AlertDialog dialog = new AlertDialog.Builder(this).setTitle("Private phone link")
                .setView(address).setNegativeButton("Cancel", null).setPositiveButton("Connect", null).create();
        dialog.setOnShowListener(ignored -> dialog.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener(button -> {
            try {
                PhoneApi next = new PhoneApi(address.getText().toString());
                if (api == null || !api.origin.equals(next.origin)) {
                    if (!composer.getText().toString().isBlank()) {
                        feedback("Finish or clear the current draft before changing host.");
                        dialog.dismiss();
                        return;
                    }
                    cancelReads();
                    api = next;
                    resetConversation("", "");
                    preferences.edit().putString(ORIGIN, next.origin).apply();
                }
                dialog.dismiss();
                loadSessions(true);
            } catch (IllegalArgumentException failure) {
                address.setError(failure.getMessage());
            }
        }));
        dialog.show();
    }

    private void loadSessions(boolean choose) {
        if (api == null || sessionsRequest != null || audioInUse()) return;
        if (choose && !composer.getText().toString().isBlank()) {
            feedback("Finish or clear the current draft before switching conversations.");
            return;
        }
        feedback("Loading saved conversations…");
        sessionsRequest = api.sessions(result -> {
            sessionsRequest = null;
            if (result.error() != null) {
                feedback(result.error());
                return;
            }
            JSONArray items = result.body().optJSONArray("items");
            if (items == null || items.length() == 0) {
                feedback("Open or create a conversation in Monitor.");
                return;
            }
            List<String> ids = new ArrayList<>();
            List<String> titles = new ArrayList<>();
            for (int i = 0; i < items.length(); i++) {
                JSONObject entry = items.optJSONObject(i);
                if (entry == null || entry.optString("id").isEmpty()) continue;
                ids.add(entry.optString("id"));
                titles.add(entry.optString("title"));
            }
            if (ids.isEmpty()) {
                feedback("No saved conversations returned by the laptop.");
                return;
            }
            feedback("");
            if (choose) {
                new AlertDialog.Builder(this).setTitle("Saved conversations")
                        .setSingleChoiceItems(titles.toArray(new String[0]), ids.indexOf(session), (dialog, selected) -> {
                            dialog.dismiss();
                            resetConversation(ids.get(selected), titles.get(selected));
                            reload();
                        }).setNegativeButton("Cancel", null).show();
            } else {
                resetConversation(ids.get(0), titles.get(0));
                reload();
            }
        });
        render();
    }

    private void resetConversation(String id, String label) {
        session = id;
        title = label;
        view = null;
        olderPage = null;
        loadFailure = "";
        noticeText = "";
        preferences.edit().putString(SESSION, session).putString(TITLE, title)
                .remove(CallService.NOTICE).apply();
    }

    private void cancelReads() {
        if (pageRequest != null) pageRequest.cancel();
        if (historyRequest != null) historyRequest.cancel();
        if (sessionsRequest != null) sessionsRequest.cancel();
        if (receiptRequest != null) receiptRequest.cancel();
        pageRequest = historyRequest = sessionsRequest = null;
        receiptRequest = null;
    }

    private void reload() {
        if (pageRequest != null) pageRequest.cancel();
        if (historyRequest != null) historyRequest.cancel();
        pageRequest = historyRequest = null;
        main.removeCallbacks(refresh);
        refreshConversation();
        render();
    }

    private void refreshConversation() {
        if (!started || api == null || session.isEmpty() || pageRequest != null) return;
        checkSubmission();
        pageRequest = api.page(session, null, result -> {
            pageRequest = null;
            if (result.error() == null) {
                view = result.body();
                loadFailure = "";
            } else {
                loadFailure = result.error();
            }
            render();
            if (started) main.postDelayed(refresh,
                    loadFailure.isEmpty() && view != null && view.optBoolean("busy") ? 1_000 : 5_000);
        });
    }

    private void checkSubmission() {
        PhoneSubmission.Pending pending = submissions.pending();
        if (pending == null || pendingCommand || receiptRequest != null) return;
        receiptRequest = api.submission(pending, result -> {
            receiptRequest = null;
            if (result.error() != null) {
                feedback("Could not check the send receipt. Check the conversation and retry the same draft.");
            } else if (!settleSubmission(pending, result.body().optJSONObject("receipt"))) {
                feedback("The laptop has no receipt yet. Send again to retry the same draft safely.");
            }
        });
    }

    private boolean settleSubmission(PhoneSubmission.Pending pending, JSONObject receipt) {
        PhoneSubmission.Settled settled = submissions.settle(pending, receipt);
        if (settled == null) return false;
        if (settled.clearDraft() && composer.getText().toString().equals(pending.text())) {
            composer.setText("");
            olderPage = null;
        }
        feedback(settled.notice());
        return true;
    }

    private void resolvePendingSend() {
        PhoneSubmission.Pending pending = submissions.pending();
        new AlertDialog.Builder(this).setTitle("Resolve pending send")
                .setMessage("Check the shared conversation or Monitor first. Resolving this check keeps the draft.")
                .setNegativeButton("Cancel", null)
                .setPositiveButton("I checked", (dialog, button) -> {
                    if (pending == null) submissions.acknowledgeLegacy();
                    else submissions.clear(pending);
                    feedback("");
                }).show();
    }

    private JSONObject displayedPage() {
        return olderPage != null ? olderPage : view == null ? null : view.optJSONObject("page");
    }

    private void loadOlder() {
        JSONObject page = displayedPage();
        if (page == null || page.isNull("before") || historyRequest != null) return;
        historyRequest = api.page(session, page.optLong("before"), result -> {
            historyRequest = null;
            if (result.error() != null) feedback(result.error());
            else {
                olderPage = result.body().optJSONObject("page");
                render();
                transcript.setSelection(0);
            }
        });
        render();
    }

    private void showLatest() {
        olderPage = null;
        render();
        transcript.setSelection(adapter.getCount() - 1);
        reload();
    }

    private void sendText() {
        String draft = composer.getText().toString();
        if (draft.isBlank() || pendingCommand || submissions.legacyPending() || audioInUse()) return;
        PhoneSubmission.Pending pending;
        try {
            pending = submissions.begin(api.origin, session, draft);
        } catch (IllegalStateException failure) {
            feedback(failure.getMessage());
            return;
        }
        if (receiptRequest != null) receiptRequest.cancel();
        receiptRequest = null;
        pendingCommand = true;
        feedback("Submitting message…");
        api.submit(pending, result -> {
            if (isDestroyed()) return;
            pendingCommand = false;
            if (result.error() == null) {
                if (!settleSubmission(pending, result.body().optJSONObject("receipt"))) {
                    feedback("The laptop did not return a send receipt. Check the conversation.");
                }
            } else {
                feedback(result.uncertain() ? "Send status unknown. Check the conversation before sending again."
                                            : result.error());
            }
            reload();
        });
    }

    private void stopWork() {
        if (audioInUse()) {
            if (service != null) service.stopAudio();
            return;
        }
        String job = stopJob();
        if (job.isEmpty() || pendingCommand) return;
        pendingCommand = true;
        feedback("Stopping reply…");
        api.command(session, "stop", PhoneApi.payload("job", job), result -> {
            if (isDestroyed()) return;
            pendingCommand = false;
            feedback(result.error() == null ? "" : result.error());
            reload();
        });
    }

    private void requestAudio(boolean voice) {
        if (audioInUse() || service == null || api == null || session.isEmpty()) return;
        requestedVoice = voice;
        ArrayList<String> permissions = new ArrayList<>();
        if (voice && checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) {
            permissions.add(Manifest.permission.RECORD_AUDIO);
        }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU
                && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED
                && !preferences.getBoolean("notification_requested", false)) {
            permissions.add(Manifest.permission.POST_NOTIFICATIONS);
            preferences.edit().putBoolean("notification_requested", true).apply();
        }
        if (permissions.isEmpty()) beginAudio(voice);
        else requestPermissions(permissions.toArray(new String[0]), PERMISSIONS);
    }

    @Override public void onRequestPermissionsResult(int code, String[] permissions, int[] results) {
        super.onRequestPermissionsResult(code, permissions, results);
        if (code != PERMISSIONS) return;
        if (requestedVoice && checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) {
            feedback("Allow microphone access in Android Settings to start a call.");
        } else {
            beginAudio(requestedVoice);
        }
    }

    private void beginAudio(boolean voice) {
        if (audioInUse() || api == null || session.isEmpty()) return;
        startingAudio = true;
        noticeText = "";
        olderPage = null;
        getSystemService(InputMethodManager.class).hideSoftInputFromWindow(composer.getWindowToken(), 0);
        render();
        try {
            startForegroundService(new Intent(this, CallService.class).setAction(CallService.START)
                    .putExtra(ORIGIN, api.origin).putExtra(SESSION, session).putExtra("voice", voice));
        } catch (IllegalStateException | SecurityException failure) {
            startingAudio = false;
            feedback("Return to Hannah and check Android permissions before starting audio.");
        }
    }

    private boolean audioInUse() {
        return startingAudio || (audio != null && audio.active());
    }

    private void audioChanged(CallService.State next) {
        CallService.State previous = audio;
        audio = next;
        if (!next.origin().isEmpty()) startingAudio = false;
        if (next.active()) {
            if (noticeText.startsWith("If the previous call ended unexpectedly")) noticeText = "";
            if (!next.session().equals(session) || api == null || !next.origin().equals(api.origin)) {
                api = new PhoneApi(next.origin());
                resetConversation(next.session(), "");
                reload();
            }
        } else if (!next.stage().isEmpty() && (previous == null || previous.active() || startingAudio)) {
            noticeText = next.stage();
            reload();
        } else if (previous != null && previous.active()) {
            noticeText = "Audio ended. Check the conversation before starting again.";
            reload();
        }
        render();
    }

    private void feedback(String message) {
        noticeText = message;
        render();
    }

    private void render() {
        boolean usingAudio = audioInUse();
        boolean connected = view != null && loadFailure.isEmpty();
        boolean idle = connected && !view.optBoolean("busy") && !usingAudio && !pendingCommand;
        boolean hasPendingSend = submissions.pending() != null || submissions.legacyPending();
        boolean canNavigate = !usingAudio && !pendingCommand && !hasPendingSend && sessionsRequest == null;
        sessions.setText(title.isEmpty() ? "Choose conversation" : title);
        host.setEnabled(canNavigate);
        audioControls.setEnabled(service != null);
        sessions.setEnabled(canNavigate && api != null);
        setText(profile, connected ? view.optString("label") : api == null ? "" : "Private Tailscale host");
        profile.setVisibility(profile.length() == 0 ? View.GONE : View.VISIBLE);
        send.setEnabled(idle && !submissions.legacyPending() && view.optBoolean("can_send"));
        discardPending.setVisibility(hasPendingSend && !pendingCommand ? View.VISIBLE : View.GONE);
        composer.setEnabled(!usingAudio && !pendingCommand && !session.isEmpty());
        call.setEnabled(idle && !hasPendingSend && service != null && view.optBoolean("can_call"));
        replay.setEnabled(idle && service != null && view.optBoolean("replay_available"));
        stop.setEnabled(!pendingCommand && (audio != null && audio.active()
                || connected && !stopJob().isEmpty()));
        setText(stop, audio != null && audio.active() && audio.voice() ? "End call" : "Stop");
        JSONObject page = displayedPage();
        older.setEnabled(historyRequest == null && page != null && !page.isNull("before"));
        latest.setEnabled(olderPage != null);
        boolean inCall = audio != null && audio.active() && audio.voice();
        int stream = usingAudio ? AudioManager.STREAM_VOICE_CALL : AudioManager.STREAM_MUSIC;
        if (getVolumeControlStream() != stream) setVolumeControlStream(stream);
        clock.setVisibility(inCall ? View.VISIBLE : View.GONE);
        if (inCall) {
            if (clock.getBase() != audio.elapsedStart()) clock.setBase(audio.elapsedStart());
            clock.start();
        } else {
            clock.stop();
        }
        String currentStage = startingAudio ? "Opening audio…" : usingAudio && audio != null ? audio.stage()
                : connected ? view.optString("stage") : "";
        if (currentStage.isEmpty() && connected && view.optBoolean("busy")) currentStage = "Laptop is busy";
        setText(stage, currentStage);
        String issue = usingAudio && audio != null ? audio.issue() : "";
        String review = connected ? view.optString("delivery_review") : "";
        if (!review.isEmpty()) review += " Check the provider and resolve it in Monitor.";
        if (issue.isEmpty()) issue = review;
        if (issue.isEmpty() && connected) issue = view.optString("error");
        if (issue.isEmpty()) issue = loadFailure;
        setText(notice, noticeText.isEmpty() ? issue : issue.isEmpty() ? noticeText : noticeText + "\n" + issue);
        notice.setVisibility(notice.length() == 0 ? View.GONE : View.VISIBLE);
        renderTranscript(page);
    }

    private String stopJob() {
        return view == null || view.isNull("stop_job") ? "" : view.optString("stop_job");
    }

    private static void setText(TextView view, String value) {
        if (!value.contentEquals(view.getText())) view.setText(value);
    }

    private void renderTranscript(JSONObject page) {
        LinkedHashMap<String, TranscriptMessage> messages = new LinkedHashMap<>();
        JSONArray rows = page == null ? null : page.optJSONArray("messages");
        if (rows != null) {
            for (int i = 0; i < rows.length(); i++) {
                JSONObject data = rows.optJSONObject(i);
                if (data == null) continue;
                TranscriptMessage message = TranscriptMessage.from(data);
                if (!message.id().isEmpty()) messages.put(message.id(), message);
            }
        }
        if (olderPage == null && audio != null && audio.active() && session.equals(audio.session())) {
            for (TranscriptMessage message : audio.messages()) messages.put(message.id(), message);
        }
        List<TranscriptMessage> next = List.copyOf(messages.values());
        if (adapter.messages.equals(next)) return;
        boolean follow = olderPage == null && transcript.getLastVisiblePosition() >= adapter.getCount() - 1;
        int top = transcript.getFirstVisiblePosition();
        View first = transcript.getChildAt(0);
        int offset = first == null ? 0 : first.getTop();
        adapter.messages = next;
        adapter.notifyDataSetChanged();
        if (follow && !next.isEmpty()) transcript.setSelection(next.size() - 1);
        else if (!next.isEmpty()) transcript.setSelectionFromTop(Math.min(top, next.size() - 1), offset);
    }

    private final class TranscriptAdapter extends BaseAdapter {
        private List<TranscriptMessage> messages = List.of();

        @Override public int getCount() { return messages.size(); }
        @Override public Object getItem(int position) { return messages.get(position); }
        @Override public long getItemId(int position) { return position; }

        @Override public View getView(int position, View recycled, ViewGroup parent) {
            TranscriptMessage message = messages.get(position);
            boolean outgoing = message.speaker().equals("Marc");
            LinearLayout container = new LinearLayout(HannahActivity.this);
            container.setPadding(outgoing ? dp(28) : 0, dp(4), outgoing ? 0 : dp(28), dp(4));
            LinearLayout bubble = new LinearLayout(HannahActivity.this);
            bubble.setOrientation(LinearLayout.VERTICAL);
            bubble.setPadding(dp(12), dp(8), dp(12), dp(8));
            GradientDrawable background = new GradientDrawable();
            background.setColor(outgoing ? OUTGOING : INCOMING);
            background.setCornerRadius(dp(12));
            bubble.setBackground(background);
            bubble.addView(text(message.speaker(), 13, ACCENT));
            bubble.addView(text(message.body(), 16, INK));
            if (!message.status().isEmpty()) bubble.addView(text(message.status(), 12, MUTED));
            container.addView(bubble, new LinearLayout.LayoutParams(-1, -2));
            return container;
        }
    }
}
