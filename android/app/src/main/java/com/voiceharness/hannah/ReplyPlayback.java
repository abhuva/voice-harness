package com.voiceharness.hannah;

import android.media.AudioAttributes;
import android.media.AudioFormat;
import android.media.AudioTrack;
import android.os.Process;
import android.os.SystemClock;

import java.util.concurrent.ArrayBlockingQueue;
import java.util.function.Consumer;

final class ReplyPlayback {
    private static final int RATE = 24_000;
    private static final int FRAME_BYTES = RATE / 50 * 2;
    private static final byte[] END = new byte[0];
    static final AudioAttributes ATTRIBUTES = new AudioAttributes.Builder()
            .setUsage(AudioAttributes.USAGE_MEDIA)
            .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH)
            .build();

    private final ArrayBlockingQueue<byte[]> frames = new ArrayBlockingQueue<>(64);
    private final Consumer<String> result;
    private final Thread worker = new Thread(this::play, "reply-playback");
    private volatile boolean stopped;
    private volatile String terminal;

    ReplyPlayback(Consumer<String> result) {
        this.result = result;
        worker.start();
    }

    boolean enqueue(byte[] frame) {
        return frame.length == FRAME_BYTES && frames.offer(frame);
    }

    boolean finish(String message) {
        terminal = message;
        return frames.offer(END);
    }

    void close() {
        stopped = true;
        worker.interrupt();
    }

    private void play() {
        AudioTrack track = null;
        try {
            Process.setThreadPriority(Process.THREAD_PRIORITY_AUDIO);
            byte[] frame = frames.take();
            if (frame == END) {
                if (!stopped) result.accept(terminal);
                return;
            }
            int minimum = AudioTrack.getMinBufferSize(RATE, AudioFormat.CHANNEL_OUT_MONO,
                    AudioFormat.ENCODING_PCM_16BIT);
            track = new AudioTrack.Builder().setAudioAttributes(ATTRIBUTES)
                    .setAudioFormat(new AudioFormat.Builder().setSampleRate(RATE)
                            .setEncoding(AudioFormat.ENCODING_PCM_16BIT)
                            .setChannelMask(AudioFormat.CHANNEL_OUT_MONO).build())
                    .setBufferSizeInBytes(Math.max(minimum, FRAME_BYTES * 4))
                    .setTransferMode(AudioTrack.MODE_STREAM).build();
            track.play();
            int samplesWritten = 0;
            while (!stopped && frame != END) {
                int offset = 0;
                while (!stopped && offset < frame.length) {
                    int count = track.write(frame, offset, frame.length - offset, AudioTrack.WRITE_NON_BLOCKING);
                    if (count < 0) throw new IllegalStateException("PCM write failed");
                    if (count == 0) Thread.sleep(5);
                    offset += count;
                }
                samplesWritten += offset / 2;
                if (!stopped) frame = frames.take();
            }
            long deadline = SystemClock.elapsedRealtime() + 1_500;
            while (!stopped && track.getPlaybackHeadPosition() < samplesWritten
                    && SystemClock.elapsedRealtime() < deadline) {
                Thread.sleep(10);
            }
            if (!stopped) result.accept(terminal);
        } catch (InterruptedException stoppedByOperator) {
            Thread.currentThread().interrupt();
        } catch (RuntimeException failure) {
            if (!stopped) result.accept("Android could not play the saved reply.");
        } finally {
            if (track != null) track.release();
        }
    }
}
