package com.voiceharness.hannah;

import android.os.Handler;
import android.os.Looper;

import org.json.JSONException;
import org.json.JSONObject;

import java.io.IOException;
import java.util.concurrent.TimeUnit;

import okhttp3.Call;
import okhttp3.Callback;
import okhttp3.HttpUrl;
import okhttp3.MediaType;
import okhttp3.OkHttpClient;
import okhttp3.Request;
import okhttp3.RequestBody;
import okhttp3.Response;
import okhttp3.ResponseBody;
import okhttp3.WebSocket;
import okhttp3.WebSocketListener;

final class PhoneApi {
    private static final Handler MAIN = new Handler(Looper.getMainLooper());
    private static final MediaType JSON = MediaType.get("application/json; charset=utf-8");
    private static final OkHttpClient CLIENT = new OkHttpClient.Builder()
            .followRedirects(false)
            .followSslRedirects(false)
            .retryOnConnectionFailure(false)
            .connectTimeout(6, TimeUnit.SECONDS)
            .pingInterval(8, TimeUnit.SECONDS)
            .build();
    private static final OkHttpClient REQUESTS = CLIENT.newBuilder()
            .callTimeout(10, TimeUnit.SECONDS)
            .build();

    record Result(JSONObject body, String error, boolean uncertain) {}

    interface ResultHandler {
        void completed(Result result);
    }

    private final HttpUrl base;
    final String origin;

    PhoneApi(String input) {
        base = HttpUrl.parse(input.trim());
        if (base == null || !base.isHttps() || !base.username().isEmpty() || !base.password().isEmpty()
                || !base.encodedPath().equals("/") || base.query() != null || base.fragment() != null) {
            throw new IllegalArgumentException("Enter the private HTTPS phone link from Monitor.");
        }
        String url = base.toString();
        origin = url.substring(0, url.length() - 1);
    }

    private Request.Builder request(HttpUrl url) {
        return new Request.Builder().url(url).header("Origin", origin);
    }

    private HttpUrl.Builder session(String id) {
        return base.newBuilder().addPathSegments("mobile/v1/session").addPathSegment(id);
    }

    Call sessions(ResultHandler callback) {
        return execute(request(base.resolve("/mobile/v1/sessions")).build(), callback);
    }

    Call page(String id, Long before, ResultHandler callback) {
        HttpUrl.Builder url = session(id);
        if (before != null) {
            url.addQueryParameter("before", before.toString());
        }
        return execute(request(url.build()).build(), callback);
    }

    Call submission(PhoneSubmission.Pending pending, ResultHandler callback) {
        return execute(request(submissionUrl(pending)).build(), callback);
    }

    void submit(PhoneSubmission.Pending pending, ResultHandler callback) {
        Request post = request(submissionUrl(pending))
                .post(RequestBody.create(payload("text", pending.text()).toString(), JSON)).build();
        execute(post, callback);
    }

    private HttpUrl submissionUrl(PhoneSubmission.Pending pending) {
        return session(pending.session()).addPathSegment("submissions").addPathSegment(pending.id()).build();
    }

    void command(String id, String action, JSONObject data, ResultHandler callback) {
        Request post = request(session(id).addPathSegment(action).build())
                .post(RequestBody.create(data.toString(), JSON)).build();
        execute(post, callback);
    }

    WebSocket openAudio(WebSocketListener listener) {
        return CLIENT.newWebSocket(request(base.resolve("/session")).build(), listener);
    }

    private Call execute(Request request, ResultHandler callback) {
        Call call = REQUESTS.newCall(request);
        call.enqueue(new Callback() {
            private void deliver(Result result) {
                MAIN.post(() -> {
                    if (!call.isCanceled()) callback.completed(result);
                });
            }

            @Override
            public void onFailure(Call ignored, IOException failure) {
                deliver(new Result(null, "Could not reach the laptop. Check Tailscale and the phone link.", true));
            }

            @Override
            public void onResponse(Call ignored, Response response) {
                try (response) {
                    ResponseBody body = response.body();
                    int code = response.code();
                    if (code == 401 || code == 403) {
                        deliver(new Result(null, "Access denied. Connect to Tailscale with an approved login.", false));
                    } else if (code == 404) {
                        deliver(new Result(null, "The laptop does not have this phone feature or conversation.", false));
                    } else if (code == 413) {
                        deliver(new Result(null, "The message is too long to send.", false));
                    } else {
                        JSONObject data = new JSONObject(body == null ? "" : body.string());
                        deliver(response.isSuccessful() ? new Result(data, null, false)
                                : new Result(null, data.optString("error", "The laptop rejected the request."), code >= 500));
                    }
                } catch (IOException | JSONException failure) {
                    deliver(new Result(null, "The laptop did not return a readable response.", true));
                }
            }
        });
        return call;
    }

    static JSONObject payload(String key, String value) {
        JSONObject data = new JSONObject();
        put(data, key, value);
        return data;
    }

    static void put(JSONObject data, String key, Object value) {
        try {
            data.put(key, value);
        } catch (JSONException failure) {
            throw new IllegalArgumentException(failure);
        }
    }
}
