package com.voiceharness.hannah;

import static org.junit.Assert.assertEquals;

import org.junit.Test;

public class ReplyVolumeTest {
    @Test public void keepsPlaybackSettingsWithinTheSliderRange() {
        assertEquals(0, ReplyVolume.limit(-1));
        assertEquals(ReplyVolume.UNITY, ReplyVolume.limit(ReplyVolume.UNITY));
        assertEquals(ReplyVolume.MAX, ReplyVolume.limit(Integer.MAX_VALUE));
    }
}
