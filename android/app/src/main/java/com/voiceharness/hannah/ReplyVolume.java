package com.voiceharness.hannah;

final class ReplyVolume {
    static final int UNITY = 100;
    static final int MAX = 200;

    private ReplyVolume() {}

    static int limit(int percent) {
        return Math.max(0, Math.min(MAX, percent));
    }
}
