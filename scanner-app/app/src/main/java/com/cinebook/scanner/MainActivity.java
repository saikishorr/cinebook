package com.cinebook.scanner;

import android.app.Activity;
import android.content.SharedPreferences;
import android.graphics.Color;
import android.graphics.Typeface;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.text.InputType;
import android.view.Gravity;
import android.view.View;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;

import com.google.mlkit.vision.barcode.common.Barcode;
import com.google.mlkit.vision.codescanner.GmsBarcodeScanner;
import com.google.mlkit.vision.codescanner.GmsBarcodeScannerOptions;
import com.google.mlkit.vision.codescanner.GmsBarcodeScanning;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/**
 * CineBook door scanner: staff sign in once, scan the ticket QR (CINEBOOK:<booking ref>) and the server
 * says whether to admit. Everything is checked on the server; the app only shows the answer.
 */
public class MainActivity extends Activity {
    private static final int GREEN = Color.rgb(27, 122, 61), RED = Color.rgb(180, 35, 35), DARK = Color.rgb(20, 20, 20);

    private final ExecutorService network = Executors.newSingleThreadExecutor();
    private final Handler ui = new Handler(Looper.getMainLooper());
    private SharedPreferences prefs;
    private GmsBarcodeScanner scanner;

    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        prefs = getSharedPreferences("scanner", MODE_PRIVATE);
        // If anything ever crashes, keep the reason and show it on the next start instead of closing silently.
        Thread.UncaughtExceptionHandler system = Thread.getDefaultUncaughtExceptionHandler();
        Thread.setDefaultUncaughtExceptionHandler((thread, error) -> {
            prefs.edit().putString("crash", android.util.Log.getStackTraceString(error)).commit();
            if (system != null) system.uncaughtException(thread, error);
        });
        String crash = prefs.getString("crash", "");
        if (!crash.isEmpty()) {
            prefs.edit().remove("crash").apply();
            LinearLayout box = page(Color.WHITE);
            text(box, "The app closed last time because of this error:", 16, RED, true);
            text(box, crash.length() > 1500 ? crash.substring(0, 1500) : crash, 12, DARK, false);
            button(box, "Continue", v -> start());
            return;
        }
        start();
    }

    private void start() {
        if (prefs.getString("token", "").isEmpty()) showLogin(null); else showHome(null);
    }

    private GmsBarcodeScanner scanner() {
        if (scanner == null) {
            scanner = GmsBarcodeScanning.getClient(this,
                    new GmsBarcodeScannerOptions.Builder().setBarcodeFormats(Barcode.FORMAT_QR_CODE).build());
        }
        return scanner;
    }

    // ---------- screens ----------

    private LinearLayout page(int background) {
        LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        box.setPadding(dp(24), dp(40), dp(24), dp(24));
        box.setBackgroundColor(background);
        ScrollView scroll = new ScrollView(this);
        scroll.setFillViewport(true);
        scroll.setBackgroundColor(background);
        scroll.addView(box);
        setContentView(scroll);
        return box;
    }

    private TextView text(LinearLayout parent, String value, int sp, int color, boolean bold) {
        TextView view = new TextView(this);
        view.setText(value);
        view.setTextSize(sp);
        view.setTextColor(color);
        if (bold) view.setTypeface(Typeface.DEFAULT_BOLD);
        view.setPadding(0, dp(6), 0, dp(6));
        parent.addView(view);
        return view;
    }

    private EditText field(LinearLayout parent, String hint, String value, int type) {
        EditText edit = new EditText(this);
        edit.setHint(hint);
        edit.setText(value);
        edit.setInputType(type);
        edit.setSingleLine(true);
        parent.addView(edit);
        return edit;
    }

    private Button button(LinearLayout parent, String label, View.OnClickListener click) {
        Button button = new Button(this);
        button.setText(label);
        button.setTextSize(20);
        button.setAllCaps(false);
        button.setOnClickListener(click);
        LinearLayout.LayoutParams params = new LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, dp(64));
        params.topMargin = dp(16);
        parent.addView(button, params);
        return button;
    }

    private void showLogin(String error) {
        LinearLayout box = page(Color.WHITE);
        text(box, "CineBook Scanner", 26, DARK, true);
        text(box, "Sign in with your CineBook staff account.", 15, Color.GRAY, false);
        EditText server = field(box, "Server, e.g. http://192.168.1.5:8000", prefs.getString("server", "http://"),
                InputType.TYPE_TEXT_VARIATION_URI);
        EditText user = field(box, "Username", prefs.getString("username", ""), InputType.TYPE_CLASS_TEXT);
        EditText pass = field(box, "Password", "", InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_PASSWORD);
        if (error != null) text(box, error, 15, RED, true);
        Button signIn = button(box, "Sign in", null);
        signIn.setOnClickListener(v -> {
            signIn.setEnabled(false);
            signIn.setText("Signing in…");
            String base = server.getText().toString().trim().replaceAll("/+$", "");
            String name = user.getText().toString().trim();
            String password = pass.getText().toString();
            prefs.edit().putString("server", base).putString("username", name).apply();   // keep them if sign-in fails
            network.execute(() -> {
                try {
                    JSONObject body = new JSONObject().put("username", name).put("password", password);
                    Reply reply = post(base + "/admin/login", body, null);
                    if (reply.code != 200) throw new Exception(reply.detail("Sign-in failed"));
                    prefs.edit().putString("server", base).putString("username", name)
                            .putString("token", reply.json.getString("token"))
                            .putString("staff", reply.json.optString("full_name", name)).apply();
                    ui.post(() -> showHome(null));
                } catch (Exception e) {
                    ui.post(() -> showLogin(message(e) + "\n\nCheck the phone is on the same Wi-Fi as the server, and that the address opens in the phone's browser."));
                }
            });
        });
    }

    private void showHome(String note) {
        LinearLayout box = page(Color.WHITE);
        text(box, "CineBook Scanner", 26, DARK, true);
        text(box, "Signed in as " + prefs.getString("staff", "") + "\n" + prefs.getString("server", ""), 14, Color.GRAY, false);
        if (note != null) text(box, note, 16, RED, true);
        button(box, "Scan ticket", v -> scan());
        button(box, "Sign out", v -> {
            prefs.edit().remove("token").apply();
            showLogin(null);
        });
    }

    private void scan() {
        try {
            scanner().startScan()
                .addOnSuccessListener(code -> check(code.getRawValue()))
                .addOnCanceledListener(() -> showHome(null))
                .addOnFailureListener(e -> showHome("Scanner unavailable: " + message(e)
                        + "\n(Needs Google Play services; the first scan downloads the scanner.)"));
        } catch (Exception e) {
            showHome("Scanner unavailable: " + message(e));
        }
    }

    private void check(String code) {
        LinearLayout box = page(Color.WHITE);
        text(box, "Checking ticket…", 24, DARK, true);
        network.execute(() -> {
            try {
                JSONObject body = new JSONObject().put("code", code == null ? "" : code).put("admit", true);
                Reply reply = post(prefs.getString("server", "") + "/admin/tickets/scan", body, prefs.getString("token", ""));
                if (reply.code == 401) {
                    prefs.edit().remove("token").apply();
                    ui.post(() -> showLogin("Your session expired. Sign in again."));
                    return;
                }
                if (reply.code != 200) throw new Exception(reply.detail("Server error " + reply.code));
                ui.post(() -> showResult(reply.json));
            } catch (Exception e) {
                ui.post(() -> showHome("Could not check the ticket: " + message(e)));
            }
        });
    }

    private void showResult(JSONObject r) {
        boolean ok = r.optBoolean("ok");
        LinearLayout box = page(ok ? GREEN : RED);
        text(box, ok ? "✔  VALID — ADMIT" : "✖  DO NOT ADMIT", 32, Color.WHITE, true);
        text(box, r.optString("message"), 20, Color.WHITE, false);
        StringBuilder details = new StringBuilder();
        line(details, "Booking", r.optString("booking_ref"));
        line(details, "Name", r.optString("customer_name"));
        line(details, "Movie", r.optString("movie"));
        line(details, "Cinema", r.optString("cinema") + (r.isNull("screen") ? "" : " · " + r.optString("screen")));
        line(details, "Show", pretty(r.optString("start_time")));
        line(details, "Seats", join(r.optJSONArray("seats")));
        line(details, "Food", join(r.optJSONArray("food")));
        line(details, "Scanned in", pretty(r.optString("checked_in_at")));
        text(box, details.toString().trim(), 18, Color.WHITE, false);
        button(box, "Scan next ticket", v -> scan());
        button(box, "Done", v -> showHome(null));
    }

    // ---------- helpers ----------

    private static void line(StringBuilder out, String label, String value) {
        if (value != null && !value.isEmpty() && !"null".equals(value)) out.append(label).append(": ").append(value).append('\n');
    }

    private static String join(JSONArray items) {
        if (items == null || items.length() == 0) return "";
        StringBuilder out = new StringBuilder();
        for (int i = 0; i < items.length(); i++) out.append(i == 0 ? "" : ", ").append(items.optString(i));
        return out.toString();
    }

    /** "2026-12-15T20:30:00+05:30" -> "2026-12-15 20:30" */
    private static String pretty(String iso) {
        if (iso == null || iso.length() < 16 || "null".equals(iso)) return "";
        return iso.substring(0, 10) + " " + iso.substring(11, 16);
    }

    private static String message(Throwable e) {
        return e.getMessage() == null ? e.getClass().getSimpleName() : e.getMessage();
    }

    private int dp(int value) {
        return Math.round(value * getResources().getDisplayMetrics().density);
    }

    private static final class Reply {
        int code;
        JSONObject json;

        String detail(String fallback) {
            return json != null && json.has("detail") ? json.opt("detail").toString() : fallback;
        }
    }

    private static Reply post(String url, JSONObject body, String token) throws Exception {
        HttpURLConnection http = (HttpURLConnection) new URL(url).openConnection();
        http.setConnectTimeout(10000);
        http.setReadTimeout(15000);
        http.setRequestMethod("POST");
        http.setDoOutput(true);
        http.setRequestProperty("Content-Type", "application/json");
        if (token != null) http.setRequestProperty("Authorization", "Bearer " + token);
        try (OutputStream out = http.getOutputStream()) {
            out.write(body.toString().getBytes(StandardCharsets.UTF_8));
        }
        Reply reply = new Reply();
        reply.code = http.getResponseCode();
        InputStream in = reply.code < 400 ? http.getInputStream() : http.getErrorStream();
        if (in != null) {
            ByteArrayOutputStream bytes = new ByteArrayOutputStream();
            byte[] buffer = new byte[4096];
            for (int n; (n = in.read(buffer)) > 0; ) bytes.write(buffer, 0, n);
            String text = bytes.toString("UTF-8");
            try {
                reply.json = new JSONObject(text);
            } catch (Exception ignored) {
                reply.json = null;
            }
        }
        http.disconnect();
        return reply;
    }
}
