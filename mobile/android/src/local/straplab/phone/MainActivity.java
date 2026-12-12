package local.straplab.phone;

import android.annotation.SuppressLint;
import android.app.Activity;
import android.app.AlertDialog;
import android.content.pm.PackageManager;
import android.content.res.ColorStateList;
import android.graphics.Color;
import android.graphics.Insets;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.graphics.drawable.RippleDrawable;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.text.InputFilter;
import android.text.InputType;
import android.text.method.DigitsKeyListener;
import android.text.method.PasswordTransformationMethod;
import android.view.Gravity;
import android.view.MenuItem;
import android.view.View;
import android.view.ViewGroup;
import android.view.WindowInsets;
import android.view.WindowInsetsController;
import android.view.WindowManager;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.PopupMenu;
import android.widget.TextView;

import org.json.JSONException;
import org.json.JSONObject;

import java.io.ByteArrayInputStream;
import java.io.IOException;
import java.util.Arrays;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

import javax.net.ssl.SSLException;

/** A read-only Mac report alongside the independent phone recorder. */
public final class MainActivity extends Activity implements RecorderService.Viewer {
    private static final ExecutorService IO = Executors.newSingleThreadExecutor();
    private static final int ACCESS_BT = 31;
    private static final int PAPER = Color.rgb(241,245,240);
    private static final int INK = Color.rgb(16,56,50);
    private static final int MINT = Color.rgb(210,234,222);
    private static final int[] PERIODS = {3600,21600,86400,604800};
    private static final String[] LABELS = {"1h","6h","24h","7d"};
    private final Handler ui = new Handler(Looper.getMainLooper());
    private final Runnable tick = () -> sync(null);
    private WebView web;
    private Button macButton, strapButton, periodButton;
    private MacClient client;
    private TextView recorderStatus;
    private AlertDialog strapDialog, modeDialog;
    private final Runnable summaryTick = this::refreshSummary;
    private AlertDialog pairingDialog;
    private int period;
    private boolean ready, visible, syncing, direct;
    private RecordingMode pendingPermission;
    private volatile int generation;

    @Override protected void onCreate(Bundle state) {
        super.onCreate(state);
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_SECURE);
        client = MacClient.shared(this);
        period = getPreferences(MODE_PRIVATE).getInt("period", 1);
        if (period < 0 || period >= PERIODS.length) period = 1;

        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setBackgroundColor(PAPER);
        LinearLayout bar = new LinearLayout(this);
        bar.setGravity(Gravity.CENTER);
        bar.setPadding(dp(8),dp(6),dp(8),dp(4));
        macButton = button(bar, 1, true, v -> {
            if (client.paired()) sync(null);
            else enterCode();
        });
        strapButton = button(bar, 1.35f, false, v -> {
            if (direct) RecorderService.stopRecording();
            else chooseRecording();
        });
        periodButton = button(bar, .81f, false, v -> choosePeriod());
        periodButton.setContentDescription("Report time window and pairing options");
        root.addView(bar);
        recorderStatus = new TextView(this);
        recorderStatus.setPadding(dp(16),dp(6),dp(16),dp(6));
        recorderStatus.setTextColor(INK);
        recorderStatus.setTextSize(14);
        root.addView(recorderStatus);
        web = new WebView(this);
        root.addView(web, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1));
        setContentView(root);
        if (Build.VERSION.SDK_INT >= 30) edgeToEdge(root);
        buttons();
        initRenderer();
    }

    @SuppressWarnings("deprecation")
    private void edgeToEdge(View root) {
        getWindow().setDecorFitsSystemWindows(false);
        WindowInsetsController controller = getWindow().getInsetsController();
        int flags = WindowInsetsController.APPEARANCE_LIGHT_STATUS_BARS
                | WindowInsetsController.APPEARANCE_LIGHT_NAVIGATION_BARS;
        if (controller != null) controller.setSystemBarsAppearance(flags, flags);
        root.setOnApplyWindowInsetsListener((v, insets) -> {
            Insets padding = insets.getInsets(WindowInsets.Type.systemBars() | WindowInsets.Type.displayCutout());
            v.setPadding(padding.left, padding.top, padding.right, padding.bottom);
            return WindowInsets.CONSUMED;
        });
        root.requestApplyInsets();
    }

    private int dp(int size) { return Math.round(size * getResources().getDisplayMetrics().density); }

    private Button button(LinearLayout bar, float weight, boolean main, View.OnClickListener tap) {
        Button b = new Button(this);
        b.setSingleLine();
        b.setAllCaps(false);
        b.setTextColor(main ? Color.WHITE : INK);
        b.setTypeface(Typeface.DEFAULT_BOLD);
        b.setAutoSizeTextTypeUniformWithConfiguration(11, 15, 1, android.util.TypedValue.COMPLEX_UNIT_SP);
        b.setPadding(dp(4), 0, dp(4), 0);
        GradientDrawable bg = new GradientDrawable();
        bg.setColor(main ? INK : MINT);
        bg.setCornerRadius(dp(16));
        b.setBackground(new RippleDrawable(ColorStateList.valueOf(0x25009977), bg, null));
        b.setOnClickListener(tap);
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(0, dp(48), weight);
        lp.setMargins(dp(3),0,dp(3),0);
        bar.addView(b,lp);
        return b;
    }

    private void buttons() {
        macButton.setText(syncing ? "Syncing…" : client.paired() ? "Sync" : "Pair Mac");
        strapButton.setText(direct ? "Stop recording" : "Record");
        periodButton.setText(LABELS[period] + "  ▾");
        macButton.setEnabled(ready && !syncing);
        strapButton.setEnabled(ready);
        periodButton.setEnabled(ready && !syncing);
        for (Button b : new Button[]{macButton,strapButton,periodButton}) {
            b.setAlpha(b.isEnabled() ? 1f : .52f);
        }
    }

    @SuppressLint("SetJavaScriptEnabled")
    @SuppressWarnings("deprecation")
    private void initRenderer() {
        web.setBackgroundColor(PAPER);
        web.setImportantForAutofill(View.IMPORTANT_FOR_AUTOFILL_NO_EXCLUDE_DESCENDANTS);
        WebSettings settings = web.getSettings();
        settings.setAllowFileAccess(false);
        settings.setAllowContentAccess(false);
        settings.setAllowFileAccessFromFileURLs(false);
        settings.setAllowUniversalAccessFromFileURLs(false);
        settings.setBlockNetworkLoads(true);
        settings.setDomStorageEnabled(false);
        settings.setCacheMode(WebSettings.LOAD_NO_CACHE);
        settings.setJavaScriptEnabled(true);
        web.setWebViewClient(new WebViewClient() {
            @Override public boolean shouldOverrideUrlLoading(WebView w, WebResourceRequest request) {
                return true;
            }
            @Override public WebResourceResponse shouldInterceptRequest(WebView w, WebResourceRequest request) {
                return new WebResourceResponse("text/plain", "utf-8", new ByteArrayInputStream(new byte[0]));
            }
            @Override public void onPageFinished(WebView w, String url) {
                if (ready || isDestroyed()) return;
                IO.execute(() -> {
                    String saved = client.cached();
                    ui.post(() -> {
                        if (isDestroyed() || ready) return;
                        ready = true;
                        buttons();
                        if (saved != null) web.evaluateJavascript(updateScript(saved), null);
                        if (visible) {
                            web.evaluateJavascript("window.strapDirect(" + direct + ")",null);
                            refreshSummary();
                            resumeMac();
                        }
                    });
                });
            }
        });
        try {
            String page = MacClient.read(getAssets().open("index.html"), MacClient.LIMIT);
            String policy = "<meta http-equiv=\"Content-Security-Policy\" content=\"default-src 'none'; "
                    + "script-src 'unsafe-inline'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'\">";
            page = page.replace("<head>", "<head>" + policy);
            web.loadDataWithBaseURL("https://straplab.invalid/", page, "text/html", null, null);
        } catch (IOException missing) {
            TextView failed = new TextView(this);
            failed.setText("Strap Lab could not load its bundled dashboard.");
            failed.setGravity(Gravity.CENTER);
            setContentView(failed);
        }
    }

    private static String quote(String text) {
        return JSONObject.quote(text).replace("\u2028", "\\u2028").replace("\u2029", "\\u2029");
    }

    private static String updateScript(String json) {
        return "window.strapUpdate(JSON.parse(" + quote(json) + "))";
    }

    private void message(String text, boolean connected) {
        if (ready && !isDestroyed()) {
            web.evaluateJavascript("window.strapStatus(" + quote(text) + "," + connected + ")", null);
        }
    }

    private void schedule(int delayMillis) {
        ui.removeCallbacks(tick);
        if (ready && visible && (client.paired() || client.awaitingReceipt())) {
            ui.postDelayed(tick, delayMillis);
        }
    }

    private String pairMessage() {
        return "Enter the 10 digits from your own Mac on trusted Wi-Fi. "
                + "Pairing syncs health data both ways automatically, including raw phone readings. "
                + "Your Mac can enable encrypted Google Drive backup over Wi-Fi or mobile data.\n\n"
                + client.addressHint();
    }

    private void listen() {
        client.start(() -> ui.post(() -> {
            if (!visible || isDestroyed()) return;
            if (pairingDialog != null) pairingDialog.setMessage(pairMessage());
            if (!syncing && !client.paired()) {
                message("Tap Pair Mac. " + client.addressHint(), false);
            }
        }));
    }

    private void resumeMac() {
        if (!ready || !visible) return;
        listen();
        buttons();
        if (client.paired() || client.awaitingReceipt()) sync(null);
        else message("Tap Pair Mac. " + client.addressHint(), false);
    }

    private boolean current(int ticket) {
        return visible && ticket == generation && !isDestroyed();
    }

    private void sync(String code) {
        if (!visible || !ready || syncing
                || (code == null && !client.paired() && !client.awaitingReceipt())) return;
        ui.removeCallbacks(tick);
        int ticket = ++generation;
        int span = PERIODS[period];
        syncing = true;
        buttons();
        IO.execute(() -> {
            if (generation != ticket) return;
            try {
                String report = client.fetch(span, code);
                ui.post(() -> render(ticket, report));
            } catch (ReverseSession.Rejected e) {
                if (e.code == 429) failure(ticket, "Too many attempts. Use a new code from the Mac.", 60000);
                else if (e.code == 401 || e.code == 403) {
                    failure(ticket, code != null ? "Code invalid or expired. Check the Mac pairing screen."
                            : "Pairing expired. Pair with the Mac again.", 15000);
                } else failure(ticket, "Mac report unavailable. Keeping the last saved view.", 15000);
            } catch (SSLException certificate) {
                failure(ticket, "Could not verify the paired Mac. Check the app and Mac pairing details.", 30000);
            } catch (IOException | JSONException | SecurityException unavailable) {
                failure(ticket, "Waiting for your Mac to connect. " + client.addressHint(), 15000);
            }
        });
    }

    private void render(int ticket, String report) {
        if (!current(ticket)) return;
        web.evaluateJavascript(updateScript(report), result -> {
            if (!current(ticket)) return;
            if (!"true".equals(result)) {
                failure(ticket, "Invalid or older report. Keeping the last saved view.", 15000);
                return;
            }
            syncing = false;
            buttons();
            message("", true);
            schedule(15000);
            IO.execute(() -> {
                try { client.save(report); }
                catch (IOException error) {
                    ui.post(() -> {
                        if (current(ticket)) message("Report visible. Offline copy could not be saved.", true);
                    });
                }
            });
        });
    }

    private void failure(int ticket, String text, int delay) {
        ui.post(() -> {
            if (!current(ticket)) return;
            syncing = false;
            message(text, false);
            buttons();
            schedule(delay);
        });
    }

    private void choosePeriod() {
        PopupMenu options = new PopupMenu(this, periodButton);
        for (int i = 0; i < LABELS.length; i++) {
            options.getMenu().add(1, i + 1, i, LABELS[i]).setCheckable(true).setChecked(i == period);
        }
        options.getMenu().add(2, 10, 10, client.paired() ? "Pair Mac again" : "Pair Mac");
        options.setOnMenuItemClickListener((MenuItem item) -> {
            if (item.getItemId() == 10) enterCode();
            else {
                period = item.getItemId() - 1;
                getPreferences(MODE_PRIVATE).edit().putInt("period",period).apply();
                buttons();
                if (client.paired()) sync(null);
                else enterCode();
            }
            return true;
        });
        options.show();
    }

    private void enterCode() {
        if (!visible || syncing) return;
        ui.removeCallbacks(tick);
        EditText code = new EditText(this);
        code.setKeyListener(DigitsKeyListener.getInstance("0123456789 "));
        code.setRawInputType(InputType.TYPE_CLASS_NUMBER | InputType.TYPE_NUMBER_VARIATION_PASSWORD);
        code.setTransformationMethod(PasswordTransformationMethod.getInstance());
        code.setImportantForAutofill(View.IMPORTANT_FOR_AUTOFILL_NO);
        code.setSaveEnabled(false);
        code.setSingleLine();
        code.setGravity(Gravity.CENTER);
        code.setFilters(new InputFilter[]{new InputFilter.LengthFilter(20)});
        code.setHint("10 digits");
        AlertDialog prompt = new AlertDialog.Builder(this).setTitle("Pair with your Mac")
                .setMessage(pairMessage())
                .setView(code).setPositiveButton("Pair", null).setNegativeButton("Cancel",null).create();
        pairingDialog = prompt;
        prompt.setOnDismissListener(d -> {
            code.getText().clear();
            if (pairingDialog == prompt) pairingDialog = null;
            if (!syncing) schedule(15000);
        });
        prompt.show();
        prompt.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener(v -> {
            String digits = code.getText().toString().replace(" ", "");
            if (!digits.matches("[0-9]{10}")) {
                code.setError("Enter all 10 digits");
                return;
            }
            prompt.dismiss();
            sync(digits);
        });
    }

    private void chooseRecording() {
        if (!visible || direct || modeDialog != null || pendingPermission != null) return;
        AlertDialog prompt = new AlertDialog.Builder(this).setTitle("How should this phone record?")
                .setMessage("Use only a strap you own or have permission to use. "
                        + "Your choice lasts until you stop, including screen-off recording and reconnects.\n\n"
                        + "Standard uses Bluetooth heart rate, beat intervals and battery when available. "
                        + "It sends no proprietary commands.\n\n"
                        + "Allow controls lets this phone query firmware and charge, start and stop pulse "
                        + "and high-rate motion and optical streams, and retry unfinished stops. "
                        + "This can drain the battery faster or interrupt other apps.\n\n"
                        + "The app saves readings locally. A paired Mac syncs them automatically and can "
                        + "enable encrypted Drive backup. Mac report exports are unencrypted. "
                        + "Wellness estimates cannot diagnose illness. Strap Lab is independent of WHOOP.")
                .setNegativeButton("Cancel", null)
                .setNeutralButton("Standard", (d, which) -> requestStrap(RecordingMode.STANDARD))
                .setPositiveButton("Allow controls", (d, which) -> requestStrap(RecordingMode.CONTROLS))
                .create();
        modeDialog = prompt;
        prompt.setOnDismissListener(d -> { if (modeDialog == prompt) modeDialog = null; });
        prompt.show();
    }

    private void requestStrap(RecordingMode choice) {
        if (!visible || direct) return;
        String[] permissions = RecorderService.permissions();
        for (String p : permissions) {
            if (checkSelfPermission(p) != PackageManager.PERMISSION_GRANTED) {
                pendingPermission = choice;
                requestPermissions(permissions, ACCESS_BT);
                return;
            }
        }
        beginStrap(choice);
    }

    @Override public void onRequestPermissionsResult(int code, String[] permissions, int[] grants) {
        super.onRequestPermissionsResult(code, permissions, grants);
        if (code != ACCESS_BT || pendingPermission == null) return;
        RecordingMode choice = pendingPermission;
        pendingPermission = null;
        if (!visible) return;
        boolean allowed = grants.length == RecorderService.permissions().length;
        for (int value : grants) allowed &= value == PackageManager.PERMISSION_GRANTED;
        if (allowed) beginStrap(choice);
        else recorderStatus.setText("Recording off · allow nearby devices and notifications in Settings.");
    }

    private void beginStrap(RecordingMode choice) {
        if (!visible || direct) return;
        try {
            RecorderService.start(this, choice);
            web.evaluateJavascript("window.scrollTo(0,0)",null);
        } catch (IllegalStateException | SecurityException unavailable) {
            recorderStatus.setText("Phone recording unavailable. Check app permissions.");
        }
    }

    private void refreshSummary() {
        ui.removeCallbacks(summaryTick);
        if (!visible || !ready || isDestroyed()) return;
        String summary = PixelStore.get(this).summary();
        web.evaluateJavascript("document.getElementById('pixelSummary').textContent=" + quote(summary),null);
        ui.postDelayed(summaryTick,4000);
    }

    @Override public void recorder(boolean enabled, String status, boolean confirming) {
        if (!visible || isDestroyed()) return;
        direct = enabled;
        recorderStatus.setText(status);
        if (strapDialog != null && !confirming) strapDialog.dismiss();
        if (ready) web.evaluateJavascript("window.strapDirect(" + direct + ")",null);
        buttons();
    }

    @Override public void found(String label, Runnable confirm) {
        if (!visible || !direct || strapDialog != null || isDestroyed()) return;
        AlertDialog prompt = new AlertDialog.Builder(this).setTitle("Use this strap?")
                .setMessage(label + " Recording continues with the screen locked. "
                        + "Only the saved strap can reconnect. Stop recording in the app or notification.")
                .setPositiveButton("Record", (d, which) -> confirm.run())
                .setNegativeButton("Cancel", (d, which) -> RecorderService.stopRecording())
                .setOnCancelListener(d -> RecorderService.stopRecording()).create();
        strapDialog = prompt;
        prompt.setOnDismissListener(d -> { if (strapDialog == prompt) strapDialog = null; });
        prompt.show();
    }

    @Override public void pulse(int bpm, double[] rrMillis, Double battery, long millis) {
        if (!visible || !direct || !ready) return;
        web.evaluateJavascript("window.strapPulse(" + bpm + "," + Arrays.toString(rrMillis)
                + "," + battery + "," + millis + ")", null);
    }

    @Override protected void onStart() {
        super.onStart();
        visible = true;
        web.onResume();
        RecorderService.attach(this);
        refreshSummary();
        resumeMac();
    }

    @Override protected void onStop() {
        visible = false;
        RecorderService.detach(this);
        generation++;
        ui.removeCallbacks(tick);
        ui.removeCallbacks(summaryTick);
        syncing = false;
        client.stop();
        if (modeDialog != null) modeDialog.dismiss();
        if (strapDialog != null) strapDialog.dismiss();
        if (pairingDialog != null) pairingDialog.dismiss();
        if (ready) web.evaluateJavascript("window.strapStatus('',false)", null);
        web.onPause();
        super.onStop();
    }

    @Override protected void onDestroy() {
        ui.removeCallbacksAndMessages(null);
        if (web.getParent() instanceof ViewGroup) ((ViewGroup)web.getParent()).removeView(web);
        web.destroy();
        super.onDestroy();
    }
}
