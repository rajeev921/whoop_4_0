package local.straplab.phone;

import android.annotation.SuppressLint;
import android.app.Activity;
import android.app.AlertDialog;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.content.res.ColorStateList;
import android.content.res.Configuration;
import android.graphics.Color;
import android.graphics.Insets;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.graphics.drawable.RippleDrawable;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.os.SystemClock;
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
import android.webkit.WebChromeClient;
import android.webkit.RenderProcessGoneDetail;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.window.OnBackInvokedDispatcher;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.PopupMenu;
import android.widget.TextView;
import android.widget.Toast;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

import java.io.ByteArrayInputStream;
import java.io.IOException;
import java.util.Arrays;
import java.util.Objects;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.function.Predicate;

import javax.net.ssl.SSLException;

/** A read-only Mac report alongside the independent phone recorder. */
public final class MainActivity extends Activity implements RecorderService.Viewer {
    private static final ExecutorService IO = Executors.newSingleThreadExecutor();
    private static final ExecutorService LOCAL_IO = Executors.newSingleThreadExecutor();
    private static final ExecutorService CHART_IO = Executors.newSingleThreadExecutor();
    private static final int ACCESS_BT = 31;
    private static final int PAPER = Color.rgb(243,246,244);
    private static final int PAPER_DARK = Color.rgb(12,18,17);
    private static final int INK = Color.rgb(14,107,84);
    private static final int INK_TEXT = Color.rgb(17,47,42);
    private static final int MINT = Color.rgb(237,243,239);
    private static final int PRIMARY_DARK = Color.rgb(94,227,184);
    private static final int ON_PRIMARY_DARK = Color.rgb(7,39,31);
    private static final int TONAL_DARK = Color.rgb(28,40,38);
    private static final int TEXT_DARK = Color.rgb(230,243,239);
    private static final int[] PERIODS = {300,3600,21600,86400,604800};
    private static final String[] LABELS = {"5m","1h","6h","24h","7d"};
    private final Handler ui = new Handler(Looper.getMainLooper());
    private final Runnable tick = () -> sync(null, false);
    private WebView web;
    private LinearLayout root, bar;
    private TextView displayNotice;
    private long nextAutoReload;
    private int rejectedSnapshots;
    private final Runnable renderTimeout = () -> recoverDisplay(false);
    private final Runnable storageTimeout = () -> {
        accepted = false;
        updateBar();
        notice("Waiting for local readings. Tap to refresh.");
    };
    private Button macButton, strapButton, periodButton;
    private MacClient client;
    private String recorderStatus = "";
    private AlertDialog strapDialog, modeDialog;
    private final Runnable summaryTick = this::refreshSummary;
    private AlertDialog pairingDialog, connectionDialog, confirmDialog;
    private int period;
    private boolean ready, visible, syncing, direct, manualSync, starting, reconnectPending;
    private boolean sensorTab;
    private volatile boolean viewBursts;
    private long nextChartAt;
    private boolean chartPending;
    private int chartGeneration;
    private final Runnable viewTick = this::refreshView;
    private String viewName; // The view the page's title names, if any.
    private boolean viewPending;
    private int viewGeneration;
    // The page took a snapshot, and drew its own controls from strapNative.
    private boolean accepted, pageControls;
    private String sentNative = "", appVersion, workoutState;
    private int offlineFailures;
    private RecordingMode pendingPermission;
    private volatile int generation, summaryGeneration;

    @Override protected void onCreate(Bundle state) {
        super.onCreate(state);
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_SECURE);
        client = MacClient.shared(this);
        SharedPreferences prefs = getPreferences(MODE_PRIVATE);
        if (!prefs.contains("periodSeconds")) {
            // 1.2 stored a zero-based index starting at 1h. An earlier 1.3
            // build could also have saved index 4, which is unambiguously 7d.
            int legacy = prefs.getInt("period", 1);
            int index = legacy >= 0 && legacy <= 4 ? Math.min(legacy + 1, 4) : 2;
            prefs.edit().putInt("periodSeconds", PERIODS[index]).apply();
        }
        period = Arrays.binarySearch(PERIODS, prefs.getInt("periodSeconds", 21600));
        if (period < 0) period = 2;
        try { appVersion = getPackageManager().getPackageInfo(getPackageName(), 0).versionName; }
        catch (PackageManager.NameNotFoundException unknown) { appVersion = ""; }

        root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setBackgroundColor(darkMode() ? PAPER_DARK : PAPER);
        bar = new LinearLayout(this);
        bar.setGravity(Gravity.CENTER);
        bar.setPadding(dp(10),dp(8),dp(10),dp(6));
        macButton = button(bar, 1, true, v -> syncNow());
        strapButton = button(bar, 1.35f, false, v -> {
            if (direct) RecorderService.stopRecording();
            else chooseRecording();
        });
        periodButton = button(bar, .81f, false, v -> choosePeriod());
        periodButton.setContentDescription("Phone history, report time window and pairing options");
        root.addView(bar);
        displayNotice = new TextView(this);
        displayNotice.setTextColor(darkMode() ? MINT : INK_TEXT);
        displayNotice.setGravity(Gravity.CENTER);
        displayNotice.setPadding(dp(12), dp(12), dp(12), dp(12));
        displayNotice.setVisibility(View.GONE);
        displayNotice.setOnClickListener(v -> recoverDisplay(true));
        root.addView(displayNotice);
        setContentView(root);
        if (Build.VERSION.SDK_INT >= 30) edgeToEdge(root);
        buttons();
        initRenderer();
        // API 36 no longer calls onBackPressed. Older versions ignore this callback without a manifest opt-in.
        if (Build.VERSION.SDK_INT >= 33) {
            getOnBackInvokedDispatcher().registerOnBackInvokedCallback(
                    OnBackInvokedDispatcher.PRIORITY_DEFAULT, this::back);
        }
    }

    @SuppressWarnings("deprecation")
    @Override public void onBackPressed() { back(); }

    // The page closes its own screens first. A page that never answers must not trap Back.
    private void back() {
        if (!ready || web == null) {
            leave();
            return;
        }
        boolean[] settled = {false};
        Runnable unanswered = () -> {
            settled[0] = true;
            leave();
        };
        ui.postDelayed(unanswered, 1000);
        web.evaluateJavascript("!!(window.strapBack&&window.strapBack())", result -> {
            if (settled[0]) return;
            settled[0] = true;
            ui.removeCallbacks(unanswered);
            if (!"true".equals(result)) leave();
        });
    }

    @SuppressWarnings("deprecation")
    private void leave() {
        if (visible && !isDestroyed()) super.onBackPressed();
    }

    private boolean darkMode() {
        return (getResources().getConfiguration().uiMode & Configuration.UI_MODE_NIGHT_MASK)
                == Configuration.UI_MODE_NIGHT_YES;
    }

    @SuppressWarnings("deprecation")
    private void edgeToEdge(View root) {
        getWindow().setDecorFitsSystemWindows(false);
        WindowInsetsController controller = getWindow().getInsetsController();
        int flags = WindowInsetsController.APPEARANCE_LIGHT_STATUS_BARS
                | WindowInsetsController.APPEARANCE_LIGHT_NAVIGATION_BARS;
        if (controller != null) controller.setSystemBarsAppearance(darkMode() ? 0 : flags, flags);
        root.setOnApplyWindowInsetsListener((v, insets) -> {
            Insets padding = insets.getInsets(WindowInsets.Type.systemBars() | WindowInsets.Type.displayCutout());
            v.setPadding(padding.left, padding.top, padding.right, padding.bottom);
            return WindowInsets.CONSUMED;
        });
        root.requestApplyInsets();
    }

    private int dp(int size) { return Math.round(size * getResources().getDisplayMetrics().density); }

    private Button button(LinearLayout bar, float weight, boolean main, View.OnClickListener tap) {
        boolean dark = darkMode();
        Button b = new Button(this);
        b.setSingleLine();
        b.setAllCaps(false);
        b.setTextColor(main ? (dark ? ON_PRIMARY_DARK : Color.WHITE) : (dark ? TEXT_DARK : INK_TEXT));
        b.setTypeface(Typeface.DEFAULT_BOLD);
        b.setAutoSizeTextTypeUniformWithConfiguration(11, 15, 1, android.util.TypedValue.COMPLEX_UNIT_SP);
        b.setPadding(dp(6), 0, dp(6), 0);
        GradientDrawable bg = new GradientDrawable();
        bg.setColor(main ? (dark ? PRIMARY_DARK : INK) : (dark ? TONAL_DARK : MINT));
        bg.setCornerRadius(dp(24));
        b.setBackground(new RippleDrawable(ColorStateList.valueOf(dark ? 0x335ee3b8 : 0x25009977), bg, null));
        b.setOnClickListener(tap);
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(0, dp(46), weight);
        lp.setMargins(dp(4),0,dp(4),0);
        bar.addView(b,lp);
        return b;
    }

    private void buttons() {
        macButton.setText(syncing ? "Syncing Mac…" : client.paired() ? "Sync Mac" : "Pair Mac");
        strapButton.setText(direct ? "Stop recording" : "Record");
        periodButton.setText(LABELS[period] + "  ▾");
        macButton.setEnabled(ready && !syncing);
        strapButton.setEnabled(ready);
        periodButton.setEnabled(ready);
        for (Button b : new Button[]{macButton,strapButton,periodButton}) {
            b.setAlpha(b.isEnabled() ? 1f : .52f);
        }
        sendNative();
    }

    // The native bar stands in whenever the page cannot be trusted to control recording.
    private void updateBar() {
        bar.setVisibility(ready && accepted && pageControls ? View.GONE : View.VISIBLE);
    }

    private void sendNative() {
        if (!ready || isDestroyed()) return;
        String state;
        try {
            state = new JSONObject().put("version", appVersion).put("paired", client.paired())
                    .put("connected", client.connected()).put("syncing", syncing)
                    .put("recording", direct).put("period", PERIODS[period])
                    .put("workout", workoutState == null ? JSONObject.NULL : workoutState).toString();
        } catch (JSONException impossible) {
            return;
        }
        if (state.equals(sentNative)) return;
        sentNative = state;
        WebView page = web;
        page.evaluateJavascript("typeof window.strapNative==='function'&&(window.strapNative(JSON.parse("
                + quote(state) + ")),true)", result -> {
            if (page != web || isDestroyed()) return;
            pageControls = "true".equals(result);
            if (!pageControls) sentNative = "";
            updateBar();
        });
    }

    private void keepScreen() {
        if (visible && ready && "live".equals(workoutState) && "workouts".equals(viewName)) {
            getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        } else {
            getWindow().clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        }
    }

    private void workoutChanged(String state) {
        workoutState = state;
        keepScreen();
        sendNative();
    }

    private void notice(String text) {
        if (!visible || isDestroyed()) return;
        displayNotice.setText(text);
        displayNotice.setVisibility(View.VISIBLE);
    }

    private void discardDisplay() {
        generation++;
        summaryGeneration++;
        chartGeneration++;
        viewGeneration++;
        viewBursts = ready = syncing = reconnectPending = false;
        accepted = pageControls = false;
        sentNative = "";
        viewName = null;
        updateBar();
        keepScreen();
        ui.removeCallbacks(viewTick);
        ui.removeCallbacks(tick);
        ui.removeCallbacks(summaryTick);
        ui.removeCallbacks(renderTimeout);
        ui.removeCallbacks(storageTimeout);
        WebView old = web;
        web = null;
        if (old != null) {
            if (old.getParent() instanceof ViewGroup) ((ViewGroup)old.getParent()).removeView(old);
            old.destroy();
        }
    }

    // Replace only the UI. Never restart recording, reset pairing, or repeat
    // a pairing code. Bound retries if a bad page repeatedly fails to load.
    private void recoverDisplay(boolean manual) {
        if (!visible || isDestroyed()) return;
        accepted = false;
        updateBar();
        long now = SystemClock.elapsedRealtime();
        if (!manual && now < nextAutoReload) {
            notice("Dashboard unavailable. Tap to reload.");
            return;
        }
        nextAutoReload = now + 60_000;
        discardDisplay();
        notice("Reloading local readings…");
        sensorTab = false;
        rejectedSnapshots = 0;
        nextChartAt = 0;
        buttons();
        initRenderer();
        ui.postDelayed(renderTimeout, 15_000);
    }

    @SuppressLint("SetJavaScriptEnabled")
    @SuppressWarnings("deprecation")
    private void initRenderer() {
        web = new WebView(this);
        root.addView(web, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1));
        web.setBackgroundColor(darkMode() ? PAPER_DARK : PAPER);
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
        // A bundled page title is only a rendering hint. No JavaScript bridge
        // or permission to control recording is exposed to the WebView.
        web.setWebChromeClient(new WebChromeClient() {
            @Override public void onReceivedTitle(WebView w, String title) {
                ViewRequest.Title named = ViewRequest.title(title);
                if (w == web && !isDestroyed() && named != null) {
                    selectView(named.view);
                    selectSensor(named.sensor);
                }
            }
        });
        web.setWebViewClient(new WebViewClient() {
            @Override public boolean onRenderProcessGone(WebView w, RenderProcessGoneDetail detail) {
                if (w == web) {
                    discardDisplay();
                    buttons();
                    if (visible) ui.post(() -> { if (web == null) recoverDisplay(false); });
                }
                return true;
            }
            @Override public boolean shouldOverrideUrlLoading(WebView w, WebResourceRequest request) {
                if (w == web && request.isForMainFrame() && request.hasGesture()) {
                    ViewRequest.Action action = ViewRequest.action(request.getUrl().toString());
                    // Posted because an action may destroy the WebView that is calling us.
                    if (action != null) ui.post(() -> {
                        if (w == web && ready && visible && !isDestroyed()) act(action);
                    });
                }
                return true;
            }
            @Override public WebResourceResponse shouldInterceptRequest(WebView w, WebResourceRequest request) {
                return new WebResourceResponse("text/plain", "utf-8", new ByteArrayInputStream(new byte[0]));
            }
            @Override public void onPageFinished(WebView w, String url) {
                if (w != web || ready || isDestroyed()) return;
                ui.removeCallbacks(renderTimeout);
                ready = true;
                viewBursts = sensorTab && visible;
                buttons();
                // A previous activity can still be waiting for the Mac on IO.
                // Start live callbacks and SQLite rendering independently.
                if (visible) {
                    showRecorderStatus();
                    RecorderService.replayCharge(MainActivity.this);
                    refreshSummary();
                    refreshView();
                    keepScreen();
                }
                IO.execute(() -> {
                    String saved = client.cached();
                    if (saved == null) return;
                    Report prepared = new Report(saved);
                    ui.post(() -> {
                        if (w != web || isDestroyed()) return;
                        w.evaluateJavascript(prepared.script, result -> {
                            if (w == web && !isDestroyed() && "true".equals(result)) applyZones(prepared);
                        });
                    });
                });
                resumeMac();
            }
        });
        try {
            String page = MacClient.read(getAssets().open("index.html"), MacClient.LIMIT);
            String policy = "<meta http-equiv=\"Content-Security-Policy\" content=\"default-src 'none'; "
                    + "script-src 'unsafe-inline'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'\">";
            page = page.replace("<head>", "<head>" + policy);
            web.loadDataWithBaseURL("https://straplab.invalid/", page, "text/html", null, null);
        } catch (IOException missing) {
            // Keep the dashboard container attached so a retry can replace
            // this WebView even if the first asset read failed.
            notice("Could not load the local dashboard. Tap to reload.");
        }
    }

    private static String quote(String text) {
        return JSONObject.quote(text).replace("\u2028", "\\u2028").replace("\u2029", "\\u2029");
    }

    private void message(String text, boolean connected) {
        if (ready && !isDestroyed()) {
            web.evaluateJavascript("window.strapStatus(" + quote(text) + "," + connected
                    + "," + client.paired() + ")", null);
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
                + "Your Mac can enable encrypted Google Drive backup over Wi-Fi or mobile data.";
    }

    private void listen() {
        client.start(() -> ui.post(() -> {
            if (!visible || isDestroyed()) return;
            sendNative();
            if (pairingDialog != null) pairingDialog.setMessage(pairMessage());
            if (!syncing && !client.paired() && !client.awaitingReceipt()) {
                message("Tap Pair Mac for first-time setup on trusted Wi-Fi.", false);
            } else if (client.connected() && (client.paired() || client.awaitingReceipt())) {
                if (syncing) {
                    reconnectPending = true;
                } else if (offlineFailures > 0) {
                    offlineFailures = 0;
                    sync(null, false);
                }
            }
        }));
    }

    private void resumeMac() {
        if (!ready || !visible) return;
        listen();
        buttons();
        if (client.paired() || client.awaitingReceipt()) sync(null, false);
        else message("Tap Pair Mac for first-time setup on trusted Wi-Fi.", false);
    }

    private boolean current(int ticket) {
        return visible && ticket == generation && !isDestroyed();
    }

    private void sync(String code, boolean userInitiated) {
        if (!visible || !ready || syncing
                || (code == null && !client.paired() && !client.awaitingReceipt())) return;
        ui.removeCallbacks(tick);
        int ticket = ++generation;
        int span = PERIODS[period];
        syncing = true;
        manualSync = userInitiated;
        reconnectPending = false;
        if (userInitiated || code != null) offlineFailures = 0;
        buttons();
        IO.execute(() -> {
            if (generation != ticket) return;
            try {
                Report report = new Report(client.fetch(span, code));
                ui.post(() -> render(ticket, span, report));
            } catch (ReverseSession.Rejected e) {
                if (e.code == 429) failure(ticket, "Too many attempts. Use a new code from the Mac.", 60000);
                else if (e.code == 401 || e.code == 403) {
                    failure(ticket, code != null ? "Code invalid or expired. Check the Mac pairing screen."
                            : "Pairing expired. Pair with the Mac again.", 15000);
                } else failure(ticket, "Mac report unavailable. Keeping the last saved view.", 15000);
            } catch (SSLException certificate) {
                failure(ticket, "Could not verify the paired Mac. Check the app and Mac pairing details.", 30000);
            } catch (IOException | JSONException | SecurityException unavailable) {
                failure(ticket, client.paired() ? "Mac report delayed. Keeping the last saved view."
                        : "Waiting for your Mac on trusted Wi-Fi.", -1);
            }
        });
    }

    // Parse and quote the report on IO. Only adopt thresholds on the UI
    // thread once the renderer accepted this exact generation and span.
    private static final class Report {
        final String json, script;
        int[] zones;
        long span;
        Report(String json) {
            this.json = json;
            script = "window.strapUpdate(JSON.parse(" + quote(json) + "))";
            try {
                JSONObject report = new JSONObject(json);
                span = Math.round(report.optDouble("end") - report.optDouble("start"));
                JSONArray arr = report.getJSONObject("coach").getJSONArray("thresholds");
                if (arr.length() == 5) {
                    int[] th = new int[5];
                    for (int i = 0; i < 5; i++) th[i] = (int)Math.ceil(arr.getDouble(i));
                    zones = th;
                }
            } catch (JSONException ignored) { }
        }
    }

    private void applyZones(Report report) {
        if (report.zones != null) PixelStore.get(this).setThresholds(report.zones);
    }

    private void render(int ticket, int requestedSpan, Report report) {
        if (!current(ticket)) return;
        if (requestedSpan != PERIODS[period]) {
            // The local view has already moved on. Fetch only the latest choice.
            syncing = false;
            sync(null, false);
            return;
        }
        web.evaluateJavascript(report.script, result -> {
            if (!current(ticket)) return;
            if (!"true".equals(result)) {
                failure(ticket, "Invalid or older report. Keeping the last saved view.", 15000);
                return;
            }
            syncing = false;
            offlineFailures = 0;
            reconnectPending = false;
            buttons();
            applyZones(report);
            message(PERIODS[period] == 300 && report.span == 3600
                    ? "Mac report covers 1h. Update Strap Lab on the Mac for 5m reports." : "", true);
            schedule(requestedSpan == PERIODS[period] ? 15000 : 0);
            IO.execute(() -> {
                try { client.save(report.json); }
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
            if (delay < 0 && reconnectPending && client.connected()
                    && (client.paired() || client.awaitingReceipt())) {
                reconnectPending = false;
                offlineFailures = 0;
                sync(null, false);
                return;
            }
            reconnectPending = false;
            message(text, false);
            if (manualSync) Toast.makeText(this, "Mac sync failed. See Device, Storage and backup.", Toast.LENGTH_LONG).show();
            buttons();
            int wait = delay >= 0 ? delay : Math.min(60000, 15000 << Math.min(2, offlineFailures++));
            schedule(wait);
        });
    }

    private void choosePeriod() {
        PopupMenu options = new PopupMenu(this, periodButton);
        for (int i = 0; i < LABELS.length; i++) {
            options.getMenu().add(1, i + 1, i, LABELS[i]).setCheckable(true).setChecked(i == period);
        }
        options.getMenu().add(2, 12, 8, "Drive backup");
        options.getMenu().add(2, 11, 9, "Reload local dashboard");
        options.getMenu().add(2, 10, 10, client.paired() ? "Mac connection" : "Pair Mac")
                .setEnabled(client.paired() || !syncing);
        options.setOnMenuItemClickListener((MenuItem item) -> {
            if (item.getItemId() == 12) {
                DriveConsent.start(this);
            } else if (item.getItemId() == 11) recoverDisplay(true);
            else if (item.getItemId() == 10) openConnection();
            else selectPeriod(item.getItemId() - 1);
            return true;
        });
        options.show();
    }

    private void selectPeriod(int index) {
        period = index;
        chartGeneration++;
        nextChartAt = 0;
        offlineFailures = 0;
        getPreferences(MODE_PRIVATE).edit().putInt("periodSeconds",PERIODS[period]).apply();
        buttons();
        refreshSummary();
        if (client.paired()) sync(null, false);
    }

    private void syncNow() {
        nextChartAt = 0;
        refreshSummary();
        if (client.paired()) sync(null, true);
        else enterCode();
    }

    private void openConnection() {
        if (client.paired()) showConnection();
        else enterCode();
    }

    private void act(ViewRequest.Action action) {
        switch (action.kind) {
            case RECORD: chooseRecording(); break;
            case STOP:
                if (direct) confirm("Stop recording?",
                        "This phone stops collecting from the strap until you record again.",
                        "Stop recording", RecorderService::stopRecording);
                break;
            case SYNC: syncNow(); break;
            case CONNECTION: openConnection(); break;
            case BACKUP: DriveConsent.start(this); break;
            case RELOAD: recoverDisplay(true); break;
            case PERIOD: selectPeriod(Arrays.binarySearch(PERIODS, action.number)); break;
            case WORKOUT_START: changeWorkout(store -> store.workoutStart(action.type)); break;
            case WORKOUT_PAUSE: changeWorkout(PixelStore::workoutPause); break;
            case WORKOUT_RESUME: changeWorkout(PixelStore::workoutResume); break;
            // A short workout is discarded, so success is that none remains open.
            case WORKOUT_FINISH:
                changeWorkout(store -> {
                    store.workoutFinish();
                    return !store.workoutOpen();
                });
                break;
            case WORKOUT_SET: changeWorkout(store -> store.workoutSet(action.number)); break;
            case WORKOUT_TYPE: changeWorkout(store -> store.workoutType(action.id, action.type)); break;
            case WORKOUT_KEEP: changeWorkout(store -> store.workoutKeep(action.id)); break;
            case WORKOUT_DISMISS: changeWorkout(store -> store.workoutDismiss(action.id)); break;
            case SLEEP_SAVE: changeStore(store -> store.sleepMarks(action.marks), "Sleep not updated."); break;
            case SLEEP_AUTO:
                changeStore(store -> store.sleepAuto(action.marks.get(0).start, action.marks.get(0).end),
                        "Sleep not updated.");
                break;
            case WORKOUT_DELETE:
                confirm("Delete this workout?",
                        "Its saved summary is removed from this phone and cannot be restored.",
                        "Delete", () -> changeWorkout(store -> store.workoutDelete(action.id)));
                break;
        }
    }

    private void confirm(String title, String message, String accept, Runnable confirmed) {
        if (!visible || confirmDialog != null) return;
        AlertDialog prompt = new AlertDialog.Builder(this).setTitle(title).setMessage(message)
                .setNegativeButton("Cancel", null)
                .setPositiveButton(accept, (d, which) -> confirmed.run()).create();
        confirmDialog = prompt;
        prompt.setOnDismissListener(d -> { if (confirmDialog == prompt) confirmDialog = null; });
        prompt.show();
    }

    private void changeWorkout(Predicate<PixelStore> change) { changeStore(change, "Workout not updated."); }

    private void changeStore(Predicate<PixelStore> change, String failure) {
        LOCAL_IO.execute(() -> {
            boolean changed;
            try { changed = change.test(PixelStore.get(this)); }
            catch (RuntimeException unavailable) { changed = false; }
            boolean saved = changed;
            ui.post(() -> {
                if (!saved && visible) Toast.makeText(this, failure, Toast.LENGTH_SHORT).show();
                refreshSummary();
                reloadView();
            });
        });
    }

    void backUpNow() {
        DriveConsent.show(this,"Backup requested. See Device, Storage and backup for progress.");
        LOCAL_IO.execute(()->{
            try { PixelStore.get(this).backUpNow(); }
            catch (RuntimeException unavailable) {
                ui.post(()->DriveConsent.show(this,"Storage unavailable. Please try again."));
            }
        });
    }

    private void showConnection() {
        if (!visible || connectionDialog != null) return;
        AlertDialog prompt = new AlertDialog.Builder(this)
                .setTitle(client.connected() ? "Mac connected" : "Mac paired")
                .setMessage("While recording, your Pixel syncs in the background when the Mac is reachable "
                        + "on trusted Wi-Fi. Sync Mac refreshes the report. No address or new code is needed.\n\n"
                        + "Only replace pairing if you changed Macs or lost the original enrollment.")
                .setPositiveButton("Done", null)
                .setNeutralButton("Troubleshoot", (d, which) -> {
                    AlertDialog details = new AlertDialog.Builder(this).setTitle("Mac discovery")
                            .setMessage("Check that the Mac helper is running on the same private Wi-Fi. "
                                    + "If discovery is blocked, Pixel Address on the Mac can use this fallback.\n\n"
                                    + client.addressHint())
                            .setPositiveButton("Done", null)
                            .setNegativeButton("Replace pairing…", (p, action) -> {
                                if (syncing) Toast.makeText(this, "Wait for the current refresh to finish.", Toast.LENGTH_SHORT).show();
                                else enterCode();
                            }).create();
                    displayConnection(details);
                }).create();
        displayConnection(prompt);
    }

    private void displayConnection(AlertDialog prompt) {
        connectionDialog = prompt;
        prompt.setOnDismissListener(d -> { if (connectionDialog == prompt) connectionDialog = null; });
        prompt.show();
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
                .setView(code).setPositiveButton("Pair", null).setNegativeButton("Cancel",null)
                .setNeutralButton("Wi-Fi help", null).create();
        pairingDialog = prompt;
        prompt.setOnDismissListener(d -> {
            code.getText().clear();
            if (pairingDialog == prompt) pairingDialog = null;
            if (!syncing) schedule(15000);
        });
        prompt.show();
        prompt.getButton(AlertDialog.BUTTON_NEUTRAL).setOnClickListener(v ->
                prompt.setMessage(pairMessage() + "\n\nManual discovery only · " + client.addressHint()));
        prompt.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener(v -> {
            String digits = code.getText().toString().replace(" ", "");
            if (!digits.matches("[0-9]{10}")) {
                code.setError("Enter all 10 digits");
                return;
            }
            prompt.dismiss();
            sync(digits, true);
        });
    }

    private void chooseRecording() {
        if (!visible || direct || modeDialog != null || pendingPermission != null) return;
        AlertDialog prompt = new AlertDialog.Builder(this).setTitle("How should this phone record?")
                .setMessage("Use only a strap you own or have permission to use. "
                        + "Your choice lasts until you stop, including screen-off recording and reconnects.\n\n"
                        + "Standard uses Bluetooth heart rate, beat intervals and battery when available. "
                        + "It records no high-rate waveforms and sends no proprietary commands.\n\n"
                        + "Allow controls lets this phone query firmware and charge, start and stop pulse "
                        + "and high-rate motion and optical streams, and retry unfinished stops. "
                        + "On an enrolled strap with supported firmware and a synced recording start, "
                        + "it also retrieves saved history without the Mac. The phone acknowledges each "
                        + "batch after verifying local storage. This can free the strap’s copy. "
                        + "If high-rate recording fails, the phone may reconnect once to try again. "
                        + "This can briefly pause pulse, drain the battery faster or interrupt other apps.\n\n"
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
        else recordingFailure("Recording off · allow nearby devices and notifications in Settings.");
    }

    private void beginStrap(RecordingMode choice) {
        if (!visible || direct) return;
        try {
            RecorderService.start(this, choice);
            starting = true;
            // The permission dialog can outlive the renderer.
            if (ready) web.evaluateJavascript("window.scrollTo(0,0)",null);
        } catch (IllegalStateException | SecurityException unavailable) {
            recordingFailure("Phone recording unavailable. Check app permissions.");
        }
    }

    private void selectSensor(boolean sensor) {
        if (sensorTab == sensor) return;
        sensorTab = sensor;
        chartGeneration++;
        viewBursts = sensor && ready && visible;
        nextChartAt = 0;
        refreshSummary();
    }

    private void selectView(String name) {
        if (Objects.equals(viewName, name)) return;
        viewName = name;
        keepScreen();
        if (name != null) {
            reloadView();
            return;
        }
        viewGeneration++;
        ui.removeCallbacks(viewTick);
        // Only the plain page draws the period chart, so it is due again now.
        nextChartAt = 0;
        if (ready && visible) refreshChart();
    }

    private void reloadView() {
        viewGeneration++;
        refreshView();
    }

    // One load at a time. A result for a view that was left is dropped.
    private void refreshView() {
        ui.removeCallbacks(viewTick);
        if (viewPending || viewName == null || !visible || !ready || isDestroyed()) return;
        viewPending = true;
        String name = viewName;
        int ticket = viewGeneration;
        CHART_IO.execute(() -> {
            String result;
            try { result = PixelStore.get(this).view(name); }
            catch (RuntimeException unavailable) { result = null; }
            String json = result;
            ui.post(() -> {
                viewPending = false;
                if (ticket != viewGeneration) {
                    refreshView();
                    return;
                }
                if (!visible || !ready || isDestroyed()) return;
                if (json != null) web.evaluateJavascript("window.strapView(JSON.parse(" + quote(json) + "))", null);
                ui.postDelayed(viewTick, json == null ? 5000 : 60_000);
            });
        });
    }

    private void refreshSummary() {
        ui.removeCallbacks(summaryTick);
        if (!visible || !ready || isDestroyed()) return;
        sendNative();
        ui.removeCallbacks(storageTimeout);
        ui.removeCallbacks(renderTimeout);
        ui.postDelayed(storageTimeout, 12_000);
        int span = PERIODS[period];
        int ticket = ++summaryGeneration;
        // Keep RR, live pulse and storage independent of the timeline.
        // The Mac never substitutes for the phone's own saved chart.
        boolean includeStorage = sensorTab;
        LOCAL_IO.execute(() -> {
            if (ticket != summaryGeneration) return;
            try {
                PixelStore store = PixelStore.get(this);
                // Snapshot the BLE counters before any optional storage scan.
                if (includeStorage) {
                    String signals = store.liveSensors().toString();
                    ui.post(() -> {
                        if (ticket == summaryGeneration && viewBursts && direct && !isDestroyed())
                            web.evaluateJavascript("window.strapSensors(" + signals + ")", null);
                    });
                }
                String workout = !store.workoutOpen() ? null : store.workoutLive() ? "live" : "paused";
                ui.post(() -> {
                    if (ticket == summaryGeneration && !isDestroyed()) workoutChanged(workout);
                });
                String snap = store.localSnapshot(span, includeStorage);
                boolean complete = snap != null;
                if (!complete && includeStorage) {
                    snap = store.localSnapshot(span, false);
                }
                String update = snap == null ? "" : "window.strapLocal(JSON.parse(" + quote(snap) + "))";
                String script = complete ? update : (update.isEmpty() ? "" : update + ",")
                        + "window.strapSummaryFailure(" + quote(store.healthSummary())
                        + "," + quote(store.sensorSummary()) + ")";
                ui.post(() -> deliverSummary(ticket, script, complete));
            } catch (RuntimeException | JSONException unavailable) {
                ui.post(() -> deliverSummary(ticket, "window.strapSummaryFailure('','')", false));
            }
        });
    }

    // At most one optional scan. The next local snapshot never waits for it.
    private void refreshChart() {
        long now = SystemClock.elapsedRealtime();
        if (chartPending || sensorTab || viewName != null || now < nextChartAt) return;
        chartPending = true;
        nextChartAt = now + 10_000;
        int span = PERIODS[period], ticket = chartGeneration;
        CHART_IO.execute(() -> {
            String result;
            try { result = PixelStore.get(this).chartSnapshot(span); }
            catch (RuntimeException unavailable) { result = null; }
            String chart = result;
            ui.post(() -> {
                chartPending = false;
                if (ticket != chartGeneration || !visible || !ready || isDestroyed() || sensorTab
                        || viewName != null) return;
                if (chart == null) {
                    nextChartAt = 0;
                    web.evaluateJavascript("window.strapChart(null)", null);
                } else {
                    web.evaluateJavascript("window.strapChart(JSON.parse(" + quote(chart) + "))", null);
                }
            });
        });
    }

    private void deliverSummary(int ticket, String script, boolean complete) {
        if (ticket != summaryGeneration || !visible || !ready || isDestroyed()) return;
        ui.removeCallbacks(storageTimeout);
        // The SQLite worker returning is not evidence that the page painted.
        // Wait for this specific view's acknowledgement, never queue more
        // snapshots behind an unresponsive renderer.
        ui.postDelayed(renderTimeout, 12_000);
        web.evaluateJavascript("window.strapViewAck((" + script + "))", result -> {
            if (ticket != summaryGeneration || !visible || !ready || isDestroyed()) return;
            ui.removeCallbacks(renderTimeout);
            // The title callback is only a fast path. Reconcile against the
            // actual panel on each completed foreground snapshot, also on resume.
            if ("1".equals(result) || "2".equals(result)) {
                rejectedSnapshots = 0;
                displayNotice.setVisibility(View.GONE);
                accepted = true;
                updateBar();
                if (sensorTab != "2".equals(result)) {
                    selectSensor("2".equals(result));
                    return;
                }
                if (!complete) nextChartAt = 0;
                else refreshChart();
            } else {
                accepted = false;
                updateBar();
                nextChartAt = 0;
                if (++rejectedSnapshots >= 2 && SystemClock.elapsedRealtime() >= nextAutoReload) {
                    recoverDisplay(false);
                    return;
                }
                notice("Local view did not refresh. Tap to reload.");
            }
            ui.postDelayed(summaryTick, sensorTab ? 5000 : 3000);
        });
    }

    private void showRecorderStatus() {
        if (ready && !isDestroyed()) {
            web.evaluateJavascript("window.strapRecorderStatus(" + quote(recorderStatus)
                    + ");window.strapDirect(" + direct + "," + client.paired() + ")", null);
        }
    }

    private void recordingFailure(String message) {
        recorderStatus = message;
        showRecorderStatus();
        Toast.makeText(this, message, Toast.LENGTH_LONG).show();
    }

    @Override public void recorder(boolean enabled, String status, boolean confirming) {
        if (!visible || isDestroyed()) return;
        direct = enabled;
        if ((starting && !enabled) || (status.startsWith("Recording paused") && !status.equals(recorderStatus))) {
            Toast.makeText(this, status, Toast.LENGTH_LONG).show();
        }
        starting = false;
        recorderStatus = status;
        if (strapDialog != null && !confirming) strapDialog.dismiss();
        showRecorderStatus();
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

    @Override public void pulse(int bpm, double[] rrMillis, long millis) {
        if (!visible || !direct || !ready) return;
        web.evaluateJavascript("window.strapPulse(" + bpm + "," + Arrays.toString(rrMillis)
                + ",null," + millis + ")", null);
    }

    @Override public void battery(double percentage, long millis) {
        if (!visible || !direct || !ready) return;
        web.evaluateJavascript("window.strapBattery(" + percentage + "," + millis + ")", null);
    }

    @Override public boolean wantsBursts() {
        return viewBursts;
    }

    @Override public void burst(String json) {
        if (!viewBursts || !direct || json == null) return;
        web.evaluateJavascript("if(window.strapBurst)window.strapBurst(" + json + ")", null);
    }

    @Override protected void onStart() {
        super.onStart();
        visible = true;
        viewBursts = ready && sensorTab;
        nextChartAt = 0;
        offlineFailures = 0;
        reconnectPending = false;
        if (web == null) recoverDisplay(false);
        if (web != null) web.onResume();
        if (!ready && web != null) {
            ui.removeCallbacks(renderTimeout);
            ui.postDelayed(renderTimeout, 15_000);
        }
        RecorderService.attach(this);
        refreshSummary();
        refreshView();
        keepScreen();
        resumeMac();
    }

    @Override protected void onStop() {
        visible = false;
        chartGeneration++;
        viewGeneration++;
        ui.removeCallbacks(viewTick);
        keepScreen();
        viewBursts = false;
        RecorderService.detach(this);
        generation++;
        summaryGeneration++;
        ui.removeCallbacks(tick);
        ui.removeCallbacks(summaryTick);
        ui.removeCallbacks(storageTimeout);
        ui.removeCallbacks(renderTimeout);
        syncing = false;
        reconnectPending = false;
        client.stop();
        if (modeDialog != null) modeDialog.dismiss();
        if (strapDialog != null) strapDialog.dismiss();
        if (pairingDialog != null) pairingDialog.dismiss();
        if (connectionDialog != null) connectionDialog.dismiss();
        if (confirmDialog != null) confirmDialog.dismiss();
        if (ready) web.evaluateJavascript("window.strapStatus('',false)", null);
        if (web != null) web.onPause();
        super.onStop();
    }

    @Override protected void onDestroy() {
        ui.removeCallbacksAndMessages(null);
        discardDisplay();
        super.onDestroy();
    }
}
