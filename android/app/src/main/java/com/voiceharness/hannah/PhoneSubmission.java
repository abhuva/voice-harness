package com.voiceharness.hannah;

import android.content.SharedPreferences;

import org.json.JSONException;
import org.json.JSONObject;

import java.util.UUID;

/** Persistent client identity for a handset submission until the host can account for it. */
final class PhoneSubmission {
    private static final String PENDING = "phone_submission";
    private static final String LEGACY = "send_pending";
    private final SharedPreferences preferences;

    record Pending(String id, String origin, String session, String text) {}

    record Settled(boolean clearDraft, String notice) {}

    PhoneSubmission(SharedPreferences preferences) {
        this.preferences = preferences;
    }

    Pending pending() {
        String saved = preferences.getString(PENDING, null);
        if (saved == null) return null;
        try {
            JSONObject data = new JSONObject(saved);
            return new Pending(data.getString("request_id"), data.getString("origin"),
                    data.getString("session"), data.getString("text"));
        } catch (JSONException failure) {
            throw new IllegalStateException("The saved send receipt needs attention.", failure);
        }
    }

    Pending begin(String origin, String session, String text) {
        Pending pending = pending();
        if (pending != null) {
            if (!pending.origin().equals(origin) || !pending.session().equals(session) || !pending.text().equals(text)) {
                throw new IllegalStateException("Restore the pending draft before retrying the send.");
            }
            return pending;
        }
        Pending next = new Pending(UUID.randomUUID().toString().replace("-", ""), origin, session, text);
        JSONObject data = PhoneApi.payload("request_id", next.id());
        PhoneApi.put(data, "text", text);
        PhoneApi.put(data, "origin", origin);
        PhoneApi.put(data, "session", session);
        if (!preferences.edit().putString(PENDING, data.toString()).commit()) {
            throw new IllegalStateException("Android could not record the submission. Try again.");
        }
        return next;
    }

    boolean clear(Pending request) {
        if (!request.equals(pending())) return false;
        preferences.edit().remove(PENDING).apply();
        return true;
    }

    Settled settle(Pending pending, JSONObject receipt) {
        if (receipt == null || receipt.optString("turn").isEmpty() || !clear(pending)) return null;
        return switch (receipt.optString("status")) {
            case "not_sent" -> new Settled(false, "The laptop recorded the message as not sent. The draft is still here.");
            case "uncertain" -> new Settled(false, "The laptop could not confirm delivery. Check the conversation.");
            case "interrupted" -> receipt.optBoolean("confirmed")
                    ? new Settled(true, "Message sent. The reply was interrupted.")
                    : new Settled(false, "The laptop recorded an interrupted send. Check the conversation.");
            case "failed" -> receipt.optBoolean("confirmed")
                    ? new Settled(true, "Message sent. The reply was incomplete.")
                    : new Settled(false, "The laptop recorded a failed reply. Check the conversation.");
            default -> new Settled(true, "");
        };
    }

    boolean legacyPending() {
        return preferences.getBoolean(LEGACY, false);
    }

    void acknowledgeLegacy() {
        preferences.edit().remove(LEGACY).apply();
    }
}
