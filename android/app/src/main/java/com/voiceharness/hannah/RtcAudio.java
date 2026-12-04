package com.voiceharness.hannah;

import android.content.Context;
import android.media.AudioAttributes;

import org.webrtc.AudioSource;
import org.webrtc.AudioTrack;
import org.webrtc.DataChannel;
import org.webrtc.IceCandidate;
import org.webrtc.MediaConstraints;
import org.webrtc.MediaStream;
import org.webrtc.MediaStreamTrack;
import org.webrtc.PeerConnection;
import org.webrtc.PeerConnectionFactory;
import org.webrtc.RtpTransceiver;
import org.webrtc.SdpObserver;
import org.webrtc.SessionDescription;
import org.webrtc.audio.JavaAudioDeviceModule;

import java.util.Collections;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

final class RtcAudio {
    interface Listener {
        void offer(String sdp);
        void connection(PeerConnection.PeerConnectionState state);
        void failed(String reason);
    }

    static final AudioAttributes ATTRIBUTES = new AudioAttributes.Builder()
            .setUsage(AudioAttributes.USAGE_VOICE_COMMUNICATION)
            .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH)
            .build();

    private static final ExecutorService MEDIA = Executors.newSingleThreadExecutor();
    private static boolean initialized;

    private final Context context;
    private final Listener listener;
    private final boolean voice;
    private volatile boolean closed;
    private PeerConnectionFactory factory;
    private PeerConnection peer;
    private AudioSource source;
    private AudioTrack microphone;

    RtcAudio(Context context, boolean voice, Listener listener) {
        this.context = context.getApplicationContext();
        this.voice = voice;
        this.listener = listener;
    }

    void start() {
        execute(() -> {
            if (!initialized) {
                PeerConnectionFactory.initialize(PeerConnectionFactory.InitializationOptions.builder(context)
                        .setEnableInternalTracer(false).createInitializationOptions());
                initialized = true;
            }
            JavaAudioDeviceModule audio = JavaAudioDeviceModule.builder(context)
                    .setAudioAttributes(ATTRIBUTES)
                    .setEnableVolumeLogger(false)
                    .setAudioRecordErrorCallback(new RecordingErrors())
                    .setAudioTrackErrorCallback(new PlaybackErrors())
                    .createAudioDeviceModule();
            try {
                factory = PeerConnectionFactory.builder().setAudioDeviceModule(audio).createPeerConnectionFactory();
            } finally {
                audio.release();
            }
            var configuration = new PeerConnection.RTCConfiguration(Collections.emptyList());
            configuration.tcpCandidatePolicy = PeerConnection.TcpCandidatePolicy.DISABLED;
            configuration.sdpSemantics = PeerConnection.SdpSemantics.UNIFIED_PLAN;
            peer = factory.createPeerConnection(configuration, new PeerEvents());
            if (peer == null) {
                listener.failed("Android could not open the WebRTC connection.");
                return;
            }
            if (voice) {
                source = factory.createAudioSource(new MediaConstraints());
                microphone = factory.createAudioTrack("handset-microphone", source);
                if (peer.addTrack(microphone, Collections.singletonList("handset")) == null) {
                    listener.failed("Android could not add the microphone to the call.");
                    return;
                }
            } else {
                var receiveOnly = new RtpTransceiver.RtpTransceiverInit(RtpTransceiver.RtpTransceiverDirection.RECV_ONLY);
                if (peer.addTransceiver(MediaStreamTrack.MediaType.MEDIA_TYPE_AUDIO, receiveOnly) == null) {
                    listener.failed("Android could not open a replay audio track.");
                    return;
                }
            }
            peer.createOffer(new SdpEvents() {
                @Override public void onCreateSuccess(SessionDescription offer) {
                    execute(() -> peer.setLocalDescription(new SdpEvents() {
                        @Override public void onSetSuccess() {
                            if (!closed) listener.offer(offer.description);
                        }
                    }, offer));
                }
            }, new MediaConstraints());
        });
    }

    void answer(String sdp) {
        execute(() -> peer.setRemoteDescription(new SdpEvents(),
                new SessionDescription(SessionDescription.Type.ANSWER, sdp)));
    }

    void close() {
        closed = true;
        MEDIA.execute(() -> {
            if (peer != null) peer.dispose();
            if (microphone != null) microphone.dispose();
            if (source != null) source.dispose();
            if (factory != null) factory.dispose();
        });
    }

    private void execute(Runnable action) {
        MEDIA.execute(() -> {
            if (closed) return;
            try {
                action.run();
            } catch (RuntimeException | LinkageError failure) {
                listener.failed("Android could not start or configure call audio.");
            }
        });
    }

    private class SdpEvents implements SdpObserver {
        @Override public void onCreateSuccess(SessionDescription sdp) {}
        @Override public void onSetSuccess() {}
        @Override public void onCreateFailure(String error) { failed(); }
        @Override public void onSetFailure(String error) { failed(); }

        private void failed() {
            if (!closed) listener.failed("Could not negotiate audio with the laptop.");
        }
    }

    private final class PeerEvents implements PeerConnection.Observer {
        @Override public void onConnectionChange(PeerConnection.PeerConnectionState state) {
            if (!closed) listener.connection(state);
        }

        // The phone initiates the checks against the laptop's advertised UDP candidate.
        @Override public void onIceCandidate(IceCandidate candidate) {}
        @Override public void onIceCandidatesRemoved(IceCandidate[] candidates) {}
        @Override public void onIceGatheringChange(PeerConnection.IceGatheringState state) {}
        @Override public void onIceConnectionChange(PeerConnection.IceConnectionState state) {}
        @Override public void onIceConnectionReceivingChange(boolean receiving) {}
        @Override public void onSignalingChange(PeerConnection.SignalingState state) {}
        @Override public void onAddStream(MediaStream stream) {}
        @Override public void onRemoveStream(MediaStream stream) {}
        @Override public void onDataChannel(DataChannel channel) {}
        @Override public void onRenegotiationNeeded() {}
    }

    private final class RecordingErrors implements JavaAudioDeviceModule.AudioRecordErrorCallback {
        @Override public void onWebRtcAudioRecordInitError(String error) { failed(); }
        @Override public void onWebRtcAudioRecordStartError(JavaAudioDeviceModule.AudioRecordStartErrorCode code,
                                                           String error) { failed(); }
        @Override public void onWebRtcAudioRecordError(String error) { failed(); }

        private void failed() {
            if (!closed) listener.failed("Android could not capture from the microphone.");
        }
    }

    private final class PlaybackErrors implements JavaAudioDeviceModule.AudioTrackErrorCallback {
        @Override public void onWebRtcAudioTrackInitError(String error) { failed(); }
        @Override public void onWebRtcAudioTrackStartError(JavaAudioDeviceModule.AudioTrackStartErrorCode code,
                                                          String error) { failed(); }
        @Override public void onWebRtcAudioTrackError(String error) { failed(); }

        private void failed() {
            if (!closed) listener.failed("Android could not play call audio.");
        }
    }
}
